"""
Compare the ledger with what the provider says each account holds, and keep a record of every
disagreement and every correction.

- A check reads the provider's balance for each account (never the main balance: only part of its
  movement is ours) and compares it with the ledger sum. The account row is locked while it reads,
  so a movement Marvin is making cannot be mistaken for a disagreement.
- A difference is **never corrected silently**. It writes a *disagreement* line to the account's
  ledger (no money in it), alerts finance and the committee, and stays open until a person
  *corrects* it: that adds a *correction* line moving the ledger to the provider's figure, with the
  reason given. If the ledger catches up on its own (a late notification), the next check closes
  it with a zero correction that says so.
- Disagreement and correction share a ``recon-<line id>`` movement id, which ties them together.
- Pool accounts should be empty once swept; a pool account holding money is reported.
- An account the provider says cannot be used through its API (for example money put to work) is
  reported.
"""

from __future__ import annotations

import time
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from funds import alerts, registry
from funds.base import NotSupported, ProviderError
from funds.models import (
    AccountKind, Direction, EntrySource, EntryStatus, FundAccount, LedgerEntry,
    ReconciliationLine, ReconciliationRun,
)


class ReconcileError(Exception):
    """The action was refused. The message says why."""


def _mid(line: ReconciliationLine) -> str:
    return f'recon-{line.pk}'


def open_disagreement(account: FundAccount):
    """The latest disagreement on an account that has not been corrected, or None."""
    for entry in account.entries.filter(status=EntryStatus.DISAGREEMENT).order_by('-pk'):
        if account.entries.filter(status=EntryStatus.CORRECTED, movement_id=entry.movement_id).exists():
            return None   # the latest one is settled; older ones were superseded by it
        return entry
    return None


def line_state(line: ReconciliationLine) -> str:
    """match, open (needs a person), corrected, or superseded (a newer check replaced it)."""
    if line.difference == 0:
        return 'match'
    mid = _mid(line)
    if line.account.entries.filter(status=EntryStatus.CORRECTED, movement_id=mid).exists():
        return 'corrected'
    latest = open_disagreement(line.account)
    return 'open' if latest is not None and latest.movement_id == mid else 'superseded'


def _measure(account: FundAccount):
    """(ledger balance, provider account) read together under a lock, or (None, reason) if unreadable."""
    provider = registry.get_provider(account.provider)
    if provider is None or not account.external_id:
        return None, 'no provider account to read'
    with transaction.atomic():
        locked = FundAccount.objects.select_for_update().get(pk=account.pk)
        try:
            remote = provider.get_account(locked.external_id)
        except NotSupported:
            return None, f'{provider.label} cannot report a balance'
        except ProviderError as exc:
            return None, f'{provider.label} could not be read: {exc}'
        return (locked.balance, remote), ''


def _write(account, ledger, remote, now, *, status, amount, direction, description, mid, source=EntrySource.RECONCILIATION):
    return LedgerEntry.objects.create(
        account=account, direction=direction, amount=amount, currency=account.currency, description=description,
        status=status, source=source, matched_by='Reconciliation', occurred_at=now, movement_id=mid,
    )


def _record(account, line, now):
    """Write the ledger line for what this check found. Returns a new disagreement entry, if one was added."""
    ledger, remote = line.ledger_balance, line.provider_balance
    existing = open_disagreement(account)
    if line.difference == 0:
        if existing is not None:
            _write(account, ledger, remote, now, status=EntryStatus.CORRECTED, amount=Decimal('0'),
                   direction=Direction.IN, mid=existing.movement_id,
                   description=f'Resolved: the ledger now matches the provider ({remote:.2f} {account.currency}); nothing to correct')
        return None
    if existing is not None:
        before = ReconciliationLine.objects.filter(pk=int(existing.movement_id.split('-')[1])).first()
        if before is not None and before.difference == line.difference:
            return None   # already recorded, still the same
    return _write(
        account, ledger, remote, now, status=EntryStatus.DISAGREEMENT, amount=Decimal('0'), direction=Direction.IN,
        mid=_mid(line),
        description=(f'Disagreement: ledger {ledger:.2f}, provider {remote:.2f}, '
                     f'difference {line.difference:.2f} {account.currency}'),
    )


def _accounts():
    return FundAccount.objects.filter(is_active=True).exclude(provider='').exclude(external_id='').exclude(kind=AccountKind.MAIN)


def _check(accounts, run_factory):
    """Measure accounts; return (lines, new_disagreements, notes)."""
    lines, new, notes = [], [], []
    now = timezone.now()
    for account in accounts:
        measured, why = _measure(account)
        if measured is None:
            notes.append(f'{account.label}: not checked, {why}.')
            continue
        ledger, remote = measured
        if not remote.usable:
            notes.append(f'{account.label}: the provider says it cannot be used through its API (for example money put to work).')
        if account.kind == AccountKind.POOL and ledger != 0:
            notes.append(f'{account.label}: holds {ledger:.2f} {account.currency}, which should have been swept.')
        line = ReconciliationLine.objects.create(
            run=run_factory(), account=account, ledger_balance=ledger, provider_balance=remote.balance)
        lines.append(line)
        added = _record(account, line, now)
        if added is not None:
            new.append((account, line))
    return lines, new, notes


def _alert(new, notes, head='Ledger and provider disagree'):
    if new:
        alerts.alert(head, '; '.join(
            f'{a.label}: ledger {l.ledger_balance:.2f}, provider {l.provider_balance:.2f} ({a.currency})' for a, l in new))
    unusable = [n for n in notes if 'cannot be used through its API' in n]
    if unusable:
        alerts.alert('An account cannot be used through the API', ' '.join(unusable))


def run_check() -> ReconciliationRun:
    """The weekly check: every account the provider can report on, recorded as a run finance can read."""
    run = ReconciliationRun.objects.create(ran_at=timezone.now())
    lines, new, notes = _check(_accounts(), lambda: run)
    run.notes = ' '.join(notes)[:300]
    run.save(update_fields=['notes'])
    _alert(new, notes)
    return run


def check_accounts(provider_id: str, external_ids) -> list:
    """
    A check prompted by a provider notification about a balance. Only a disagreement leaves a record.

    The ledger may be a moment behind (the payment's own notification can arrive after the balance's),
    so a difference is read again after a short wait before it is believed.
    """
    accounts = _accounts().filter(provider=provider_id)
    if '*' not in external_ids:
        accounts = accounts.filter(external_id__in=[str(i) for i in external_ids])
    accounts = list(accounts)
    suspects = []
    for account in accounts:
        measured, _ = _measure(account)
        if measured and measured[0] != measured[1].balance:
            suspects.append(account)
    if not suspects:
        # Even so, a disagreement that has since healed should be closed.
        for account in accounts:
            if open_disagreement(account) is not None:
                suspects.append(account)
    if not suspects:
        return []
    wait = getattr(settings, 'FUNDS_RECONCILE_SETTLE_SECONDS', 8)
    if wait:
        time.sleep(wait)
    run = None

    def factory():
        nonlocal run
        if run is None:
            run = ReconciliationRun.objects.create(
                ran_at=timezone.now(), notes='Checked when the provider reported a balance change.')
        return run

    lines, new, notes = _check(suspects, factory)
    _alert(new, notes)
    return new


def correct(line: ReconciliationLine, *, reason: str) -> LedgerEntry:
    """
    Bring the ledger to the provider's figure with a correction line that says why.

    Refused unless this line is the account's open disagreement. It re-reads both figures first, so
    the correction is for the difference as it is now, and does nothing if it has gone.
    """
    reason = (reason or '').strip()
    if not reason:
        raise ReconcileError('Say why the ledger is being corrected.')
    account = line.account
    state = line_state(line)
    if state == 'corrected':
        raise ReconcileError('This disagreement has already been corrected.')
    if state != 'open':
        raise ReconcileError('This is not the account\'s open disagreement. Check again for the latest.')
    with transaction.atomic():
        measured, why = _measure(account)
        if measured is None:
            raise ReconcileError(f'The provider could not be read: {why}')
        ledger, remote = measured
        difference = remote.balance - ledger
        mid = _mid(line)
        now = timezone.now()
        if difference == 0:
            return _write(account, ledger, remote, now, status=EntryStatus.CORRECTED, amount=Decimal('0'),
                          direction=Direction.IN, mid=mid,
                          description=f'Resolved: the ledger now matches the provider; nothing to correct. {reason}')
        return _write(
            account, ledger, remote, now, status=EntryStatus.CORRECTED, amount=abs(difference),
            direction=Direction.IN if difference > 0 else Direction.OUT, mid=mid,
            description=f'Correction to match the provider: {reason} (ledger was {ledger:.2f}, provider {remote.balance:.2f})',
        )


def due(now=None) -> bool:
    """Whether the weekly check is due: none yet, or the last full run was long enough ago."""
    now = now or timezone.now()
    days = getattr(settings, 'FUNDS_RECONCILE_DAYS', 7)
    last = ReconciliationRun.objects.exclude(notes__startswith='Checked when').first()
    return last is None or now - last.ran_at >= timedelta(days=days) - timedelta(minutes=5)
