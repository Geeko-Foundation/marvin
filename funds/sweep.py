"""
Move matched inbound money out of the pool or shared-intake account into the event's own account.

Each credit is one movement, keyed on the credit itself (``sweep-<provider>-<its id at the provider>``), so a retry, a
repeated webhook or two runs at once cannot move it twice: the provider is given the same
idempotency key and the ledger pair is only written once. A sweep that fails leaves the money
where it is, visible on the pool account, and raises an alert. Pool accounts are empty after a
clean run.

Off unless ``settings.FUNDS_INBOUND_ENABLED`` is true. ``FUNDS_SWEEP_RUN_LIMIT`` (currency to
amount) caps what one run may move, for the first live runs.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from funds import alerts, lifecycle, registry
from funds.base import NotSupported, ProviderError
from funds.models import (
    AccountKind, Direction, EntrySource, EntryStatus, FundAccount, LedgerEntry,
)

logger = logging.getLogger('marvin.funds')

SWEEPABLE_KINDS = (AccountKind.POOL, AccountKind.SHARED_INTAKE)


def enabled() -> bool:
    return bool(getattr(settings, 'FUNDS_INBOUND_ENABLED', False))


def movement_id_for(entry: LedgerEntry) -> str:
    # The provider's own id for the credit, not the row id: row ids restart when the database is
    # rebuilt, and a provider would then replay an earlier sweep instead of moving this one.
    key = f'sweep-{entry.provider}-{entry.external_id}'
    by_row = f'sweep-{entry.pk}'
    if not entry.external_id or len(key) > 64:
        return by_row
    # Sweeps recorded before this change used the row id: keep that key so they are not moved again.
    return by_row if LedgerEntry.objects.filter(movement_id=by_row).exists() else key


def pending() -> list[LedgerEntry]:
    """Matched credits still sitting in a pool or shared-intake account, oldest first."""
    done = set(
        LedgerEntry.objects.filter(movement_id__startswith='sweep-').values_list('movement_id', flat=True)
    )
    return [
        e for e in (
            LedgerEntry.objects
            .filter(direction=Direction.IN, status=EntryStatus.MATCHED, allocated_to__isnull=False,
                    account__kind__in=SWEEPABLE_KINDS, reversals__isnull=True)
            .select_related('account', 'allocated_to').order_by('occurred_at', 'pk')
        )
        if movement_id_for(e) not in done
    ]


@dataclass
class SweepReport:
    swept: list = field(default_factory=list)
    failed: list = field(default_factory=list)      # (entry, reason)
    skipped: list = field(default_factory=list)     # (entry, reason) not attempted, such as over the cap
    would_sweep: list = field(default_factory=list)  # dry run only

    @property
    def clean(self) -> bool:
        return not self.failed


class SweepError(Exception):
    pass


def _record_conversion(entry, target, conversion, movement_id):
    now = timezone.now()
    LedgerEntry.objects.create(
        account=entry.account, direction=Direction.OUT, amount=conversion.source_amount,
        currency=conversion.source_currency, status=EntryStatus.MOVED, source=EntrySource.MANUAL,
        matched_by='Swept to event account', occurred_at=now, movement_id=movement_id,
        description=f'Swept and converted to {target.label}',
    )
    LedgerEntry.objects.create(
        account=target, direction=Direction.IN, amount=conversion.target_amount,
        currency=conversion.target_currency, status=EntryStatus.MOVED, source=EntrySource.MANUAL,
        matched_by='Swept to event account', occurred_at=now, movement_id=movement_id,
        description=f'Donation swept from {entry.account.label}',
        original_amount=conversion.source_amount, original_currency=conversion.source_currency,
        rate=conversion.rate, fee=conversion.fee,
    )


def sweep_entry(entry: LedgerEntry) -> bool:
    """Sweep one matched credit. Returns False if it was already swept. Raises SweepError on failure."""
    source, target = entry.account, entry.allocated_to
    movement_id = movement_id_for(entry)
    if LedgerEntry.objects.filter(movement_id=movement_id).exists():
        return False
    if target is None or not target.is_active or target.kind != AccountKind.EVENT:
        raise SweepError('the event account is closed or missing')
    if source.provider != target.provider:
        raise SweepError('the pool and event accounts are at different providers')
    try:
        if source.currency == target.currency:
            lifecycle.move(source, target, entry.amount, description='Donation swept',
                           movement_id=movement_id)
            return True
        provider = registry.get_provider(source.provider)
        if provider is None or not provider.can('convert'):
            raise SweepError(f'the provider cannot convert {source.currency} to {target.currency}')
        with transaction.atomic():
            FundAccount.objects.select_for_update().filter(pk__in=[source.pk, target.pk]).order_by('pk').count()
            if LedgerEntry.objects.filter(movement_id=movement_id).exists():
                return False
            conversion = provider.convert(
                source.external_id, target.external_id, entry.amount, source.currency, target.currency,
                idempotency_key=movement_id,
            )
            _record_conversion(entry, target, conversion, movement_id)
        return True
    except (lifecycle.LifecycleError, ProviderError, NotSupported) as exc:
        raise SweepError(str(exc)) from exc


def sweep_pending(*, dry_run: bool = False) -> SweepReport:
    """Sweep everything waiting, oldest first, within the per-run limits. Alerts on any failure."""
    report = SweepReport()
    if not enabled():
        return report
    limits = getattr(settings, 'FUNDS_SWEEP_RUN_LIMIT', {}) or {}
    moved = defaultdict(Decimal)
    for entry in pending():
        limit = limits.get(entry.currency)
        if limit is not None and moved[entry.currency] + entry.amount > Decimal(str(limit)):
            report.skipped.append((entry, f'over the run limit of {limit} {entry.currency}'))
            continue
        if dry_run:
            report.would_sweep.append(entry)
            moved[entry.currency] += entry.amount
            continue
        try:
            if sweep_entry(entry):
                report.swept.append(entry)
                moved[entry.currency] += entry.amount
        except SweepError as exc:
            logger.exception('Sweep of entry %s failed', entry.pk)
            report.failed.append((entry, str(exc)))
            alerts.alert(
                'Donation not swept',
                f'{entry.amount} {entry.currency} for {entry.allocated_to.label} is still in '
                f'{entry.account.label}: {exc}.',
            )
    return report
