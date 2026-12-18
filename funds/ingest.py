"""
Turn incoming payments from any provider into ledger entries, safely and repeatably.

Until matching exists (T8) nothing is attached to an event: every credit is recorded as HELD on
the account it arrived in, so it shows in suspense and in that account's balance, and a person
decides. A payment already recorded is skipped, so a repeated webhook or statement is harmless.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from django.conf import settings

from funds import matching
from funds.base import FundsProvider, IncomingPayment
from funds.models import AccountKind, Direction, EntryStatus, FundAccount, LedgerEntry

# A statement is re-read from a little before where the last one stopped, because
# notifications can arrive out of order. The unique provider id makes the overlap harmless.
OVERLAP = timedelta(days=1)
FIRST_LOOKBACK = timedelta(days=90)

UNMATCHED = 'Not matched yet'


def _account_for(payment: IncomingPayment) -> FundAccount:
    account = FundAccount.objects.filter(provider=payment.provider, external_id=payment.account_external_id).first()
    if account:
        return account
    # Money in an account we do not know: keep it visible rather than drop it.
    account, _ = FundAccount.objects.get_or_create(
        provider=payment.provider, external_id=payment.account_external_id,
        defaults={
            'label': f'Unregistered account {payment.account_external_id}',
            'kind': AccountKind.SUSPENSE, 'currency': payment.currency,
        },
    )
    return account


def record(payments: list[IncomingPayment]) -> list[LedgerEntry]:
    """Record payments not seen before. Returns only the entries created."""
    created = []
    for payment in sorted(payments, key=lambda p: p.occurred_at):
        if LedgerEntry.objects.filter(provider=payment.provider, external_id=payment.external_id).exists():
            continue
        account = _account_for(payment)
        # Matching is off until inbound is switched on; until then every credit is held.
        decision = None
        if getattr(settings, 'FUNDS_INBOUND_ENABLED', False):
            decision = matching.match(account, payment.occurred_at, payment.payer_reference)
        matched = decision is not None and decision.event_account is not None
        try:
            with transaction.atomic():
                created.append(LedgerEntry.objects.create(
                    account=account, direction=Direction.IN, amount=payment.amount, currency=payment.currency,
                    description=f'Received from {payment.payer_name}' if payment.payer_name else 'Received',
                    status=EntryStatus.MATCHED if matched else EntryStatus.HELD, source=payment.source,
                    matched_by=decision.rule if matched else (decision.reason if decision else UNMATCHED),
                    allocated_to=decision.event_account if matched else None,
                    provider=payment.provider, external_id=payment.external_id, occurred_at=payment.occurred_at,
                    payer_name=payment.payer_name, payer_reference=payment.payer_reference,
                ))
        except IntegrityError:
            continue  # recorded by a concurrent run between the check and the insert
    return created


def sync_account(provider: FundsProvider, account: FundAccount) -> list[LedgerEntry]:
    """Read one account's credits from its provider and record the new ones."""
    since = (account.synced_through - OVERLAP) if account.synced_through else timezone.now() - FIRST_LOOKBACK
    payments = provider.list_incoming(account.external_id, since)
    created = record(payments)
    if payments:
        account.synced_through = max(p.occurred_at for p in payments)
        account.save(update_fields=['synced_through'])
    return created
