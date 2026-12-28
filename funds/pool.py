"""
The inbound pool: reusable accounts that carry donations for one event at a time.

Each pool account has payment details donors can pay into. It is assigned to one event for a
period (``InboundAssignment``, history that is never overwritten). Matching (``funds.matching``)
only trusts a payment that arrives inside that period with that event's reference, and a sweep
(``funds.sweep``) then moves it into the event's own account, so a pool account is empty again.

- An account is **free** for a period only if no assignment's span (from its start to the end of
  its quarantine) overlaps that period and the account holds nothing.
- After an assignment ends the account **quarantines** for ``FUNDS_WINDOW_DAYS`` (45), so a late
  payment cannot be mistaken for the next event's. Quarantine counts as taken.
- A new account is opened at the provider **only when none is free**, up to ``FUNDS_POOL_SLOTS``
  per currency, and only for ``FUNDS_INBOUND_CURRENCIES``.
- An account that already has payment details can be added by finance (``add``), such as the one of a
  finished event. It gets a neutral name and quarantines first. None is ever deleted at the provider:
  details that are gone cannot be brought back.
- When all slots are taken the request is queued and finance and the committee are alerted; the
  queue is served oldest first as slots free up (``process_waiting``).

Off unless ``settings.FUNDS_INBOUND_ENABLED`` is true.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from itertools import count

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.utils import timezone

from funds import alerts, lifecycle, registry
from funds.base import NotSupported, ProviderError
from funds.models import AccountKind, FundAccount, InboundAssignment, PoolWaiting


class PoolError(Exception):
    """The request was refused. The message says why, in words for finance."""


def currencies() -> tuple:
    return tuple(getattr(settings, 'FUNDS_INBOUND_CURRENCIES', ('EUR', 'GBP', 'USD')))


def slot_limit() -> int:
    return getattr(settings, 'FUNDS_POOL_SLOTS', 10)


def quarantine() -> timedelta:
    return timedelta(days=getattr(settings, 'FUNDS_WINDOW_DAYS', 45))


def slot_state(account: FundAccount, now: datetime):
    """(state, assignment) for a pool account: free, used, quarantine or holding."""
    latest = account.assignments.first()  # newest first
    if latest is None:
        return ('free' if account.balance == 0 else 'holding'), None
    if now <= latest.valid_until:
        return 'used', latest
    if now < latest.quarantine_until:
        return 'quarantine', latest
    # Quarantine is over, but money left in it must be cleared before the account is reused.
    return ('free' if account.balance == 0 else 'holding'), latest


def _available(account: FundAccount, start: datetime, end: datetime) -> bool:
    if account.assignments.filter(valid_from__lt=end, quarantine_until__gt=start).exists():
        return False
    return account.balance == 0


def _pool_provider(provider_id: str = ''):
    wanted = provider_id or getattr(settings, 'FUNDS_POOL_PROVIDER', '')
    for provider in registry.get_all_providers():
        if wanted and provider.provider_id != wanted:
            continue
        if provider.can('create_accounts') and provider.can('receive_payments'):
            return provider
    raise PoolError('No configured provider can open accounts that receive payments.')


def _existing_pool_jar(provider, label: str, currency: str):
    """
    Adopt the provider's own account of this name instead of opening a second, or None if there is none.

    The account's payment details are fetched for it; without them it cannot be a pool slot, so it is
    refused rather than recorded half-usable. One already recorded here is refused too.
    """
    try:
        found = lifecycle._existing_jar(provider, label, currency)
    except lifecycle.LifecycleError as exc:
        raise PoolError(str(exc)) from exc
    if found is None:
        return None
    if FundAccount.objects.filter(provider=provider.provider_id, external_id=found.external_id).exists():
        raise PoolError(f'The account called {label} at {provider.label} is already recorded here for something else.')
    details = found.receiving_details
    if not details:
        try:
            details = provider.receiving_details_for(found.external_id, currency)
        except (NotSupported, ProviderError) as exc:
            raise PoolError(f'{provider.label} already has an account called {label}, but its payment details '
                            f'could not be fetched ({exc}). Nothing was opened.') from exc
    return FundAccount.objects.create(
        label=label, kind=AccountKind.POOL, currency=currency, provider=provider.provider_id,
        external_id=found.external_id, receiving_details=details,
    )


def _next_label(provider_id: str, currency: str, also_taken=()) -> str:
    """The next free name, like ``Pool EUR 03``."""
    slots = FundAccount.objects.filter(kind=AccountKind.POOL, provider=provider_id, currency=currency)
    taken = {*slots.values_list('label', flat=True), *also_taken}
    return next(label for n in count(1) if (label := f'Pool {currency} {n:02d}') not in taken)


def reusable(provider_id: str = '') -> list[dict]:
    """
    Accounts that already have payment details and could join the pool, for finance to choose from.

    In a pool currency and not in use here: either unknown to Marvin, or an event's account that has been
    closed, which means its payments are finished and it was swept empty.
    """
    provider = _pool_provider(provider_id)
    try:
        details, listed = provider.issued_details(), provider.list_accounts()
    except ProviderError as exc:
        raise PoolError(f'{provider.label} could not list its accounts and their details: {exc}') from exc
    known = {a.external_id: a for a in FundAccount.objects.filter(provider=provider.provider_id)}
    found = []
    for account in listed:
        row = known.get(account.external_id)
        in_use = row is not None and (row.is_active or row.kind != AccountKind.EVENT)
        if account.external_id in details and account.currency in currencies() and account.usable \
                and not account.standard and not in_use:
            others = [a.label for a in listed if a is not account]
            found.append({'account': account, 'details': details[account.external_id], 'closed': row,
                          'new_name': _next_label(provider.provider_id, account.currency, others)})
    return found


def add(external_id: str, provider_id: str = '') -> tuple[FundAccount, bool]:
    """
    Put one of the ``reusable`` accounts into the pool. Returns it, and whether the provider took its new name.

    The provider is asked again, so only an account that is really free can be added.
    """
    provider = _pool_provider(provider_id)
    chosen = next((c for c in reusable(provider_id) if c['account'].external_id == external_id), None)
    if chosen is None:
        raise PoolError('That account is in use, or it has no payment details.')
    account, closed = chosen['account'], chosen['closed']
    if account.balance:
        raise PoolError(f'{account.label} still holds {account.balance} {account.currency}. Move that out first.')
    slots = FundAccount.objects.filter(kind=AccountKind.POOL, provider=provider.provider_id, currency=account.currency)
    if slots.count() >= slot_limit():
        raise PoolError(f'The pool already has {slot_limit()} {account.currency} accounts, which is the limit.')
    now = timezone.now()
    try:
        with transaction.atomic():
            if closed:
                # The event keeps its own row and ledger; only the account behind it moves to the pool.
                closed.external_id = ''
                closed.save(update_fields=['external_id'])
            slot = FundAccount.objects.create(
                label=chosen['new_name'], kind=AccountKind.POOL, currency=account.currency,
                provider=provider.provider_id, external_id=external_id, receiving_details=chosen['details'],
                synced_through=now,
            )
            if closed and closed.owner_id:
                InboundAssignment.objects.create(
                    account=slot, owner_type=closed.owner_type, owner_id=closed.owner_id,
                    owner_label=str(closed.owner or closed.label), valid_from=closed.created_at, valid_until=now,
                    quarantine_until=now + quarantine(),
                )
    except IntegrityError as exc:
        raise PoolError('That account was added a moment ago.') from exc
    try:
        provider.rename_account(external_id, slot.label)
    except ProviderError:
        return slot, False
    return slot, True


def _open_slot(currency: str, provider_id: str) -> FundAccount:
    provider = _pool_provider(provider_id)
    label = _next_label(provider.provider_id, currency)
    present = _existing_pool_jar(provider, label, currency)
    if present is not None:
        return present
    try:
        # A fresh key each time: pool:<currency>:<number> repeats on every Marvin using this provider
        # profile, and Wise replays the old reply (403 non.existing.balance once that jar is gone).
        # The name check above is what stops a second jar after a lost reply.
        made = provider.create_account(
            label, currency, receives_payments=True, idempotency_key=f'pool:{uuid.uuid4()}',
        )
    except ProviderError as exc:
        raise PoolError(f'{provider.label} could not open an account that receives payments: {exc}') from exc
    if not made.receiving_details:
        raise PoolError(f'{provider.label} opened account {made.external_id} but gave no payment details for it.')
    return FundAccount.objects.create(
        label=label, kind=AccountKind.POOL, currency=currency, provider=provider.provider_id,
        external_id=made.external_id, receiving_details=made.receiving_details,
    )


def _allocate(owner, currency: str, start: datetime, end: datetime, provider_id: str):
    """Give the event a pool account for the period, opening one if allowed. None if none is possible."""
    accounts = list(
        FundAccount.objects.select_for_update()
        .filter(kind=AccountKind.POOL, is_active=True, currency=currency).order_by('label')
    )
    chosen = next((a for a in accounts if _available(a, start, end)), None)
    if chosen is None:
        if len(accounts) >= slot_limit():
            return None
        chosen = _open_slot(currency, provider_id)
    return InboundAssignment.objects.create(
        account=chosen, owner_type=ContentType.objects.get_for_model(owner), owner_id=owner.pk,
        owner_label=str(owner), valid_from=start, valid_until=end, quarantine_until=end + quarantine(),
    )


def assign(owner, currency: str, *, valid_until: datetime, valid_from: datetime | None = None,
           provider_id: str = ''):
    """
    Give an event inbound account details for a period. Returns the ``InboundAssignment``, or a
    ``PoolWaiting`` when every slot is taken (finance and the committee are alerted).
    Asking again for the same event and currency returns what it already has.
    """
    if not getattr(settings, 'FUNDS_INBOUND_ENABLED', False):
        raise PoolError('Inbound money is switched off (FUNDS_INBOUND_ENABLED is false).')
    currency = currency.upper()
    if currency not in currencies():
        raise PoolError(f'Inbound payments are supported in {", ".join(currencies())} only, not {currency}.')
    now = timezone.now()
    start = valid_from or now
    if valid_until <= start:
        raise PoolError('The period must end after it starts.')
    if lifecycle.open_account_for(owner) is None:
        raise PoolError(f'{owner} has no open account yet. Open and fund its account first.')

    owner_type = ContentType.objects.get_for_model(owner)
    held = InboundAssignment.objects.filter(
        owner_type=owner_type, owner_id=owner.pk, account__currency=currency,
        valid_from__lt=valid_until, valid_until__gt=start,
    ).first()
    if held:
        return held
    waiting = PoolWaiting.objects.filter(owner_type=owner_type, owner_id=owner.pk, currency=currency).first()
    if waiting:
        return waiting

    with transaction.atomic():
        assignment = _allocate(owner, currency, start, valid_until, provider_id)
        if assignment:
            return assignment
        waiting = PoolWaiting.objects.create(
            owner_type=owner_type, owner_id=owner.pk, owner_label=str(owner), currency=currency,
            valid_from=start, valid_until=valid_until, provider=provider_id,
        )
    alerts.alert(
        'No inbound account free',
        f'All {slot_limit()} {currency} accounts are in use or in quarantine. {owner} is waiting for one.',
    )
    return waiting


def process_waiting() -> list[InboundAssignment]:
    """Serve the queue, oldest first, with whatever has freed up. Run it regularly."""
    if not getattr(settings, 'FUNDS_INBOUND_ENABLED', False):
        return []
    done = []
    now = timezone.now()
    for waiting in list(PoolWaiting.objects.all()):
        if waiting.valid_until <= now:
            waiting.delete()          # the event is over; nothing left to wait for
            continue
        owner = waiting.owner
        if owner is None or lifecycle.open_account_for(owner) is None:
            continue
        try:
            with transaction.atomic():
                assignment = _allocate(owner, waiting.currency, max(waiting.valid_from, now),
                                       waiting.valid_until, waiting.provider)
                if assignment:
                    waiting.delete()
        except PoolError as exc:
            alerts.alert('Inbound account could not be opened', f'{waiting.owner_label}: {exc}')
            continue
        if assignment:
            done.append(assignment)
    return done
