"""
The life of an event's account: open it, fund it from the main balance, close it and sweep back.

Provider-neutral and host-independent. The host (an event) is passed in as an object and is only
used through a generic link. What "payments still open" means is the host's business, so it is
asked through ``settings.FUNDS_CLOSE_CHECKS``: dotted paths to functions that take the host object
and return a list of reasons it cannot be closed yet. No reasons means it can.

Every movement is two ledger rows (out of one account, into the other) sharing a ``movement_id``,
and that id is also the idempotency key sent to the provider, so a retry never moves money twice.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from funds import reconcile, registry
from funds.base import FundsProvider, NotSupported, ProviderError
from funds.models import (
    AccountKind, Direction, EntrySource, EntryStatus, FundAccount, LedgerEntry,
)


class LifecycleError(Exception):
    """The step was refused. The message says why, in words for finance."""


def event_code(owner) -> str:
    """A short stable code for a host object, such as ``EVT0042``. Matching (T8) builds on it."""
    return f'EVT{owner.pk:04d}'


def jar_name(owner, currency: str = '') -> str:
    """
    The name an event's account gets at the provider.

    The host decides it (``settings.FUNDS_ACCOUNT_NAME``, a function taking the host object and the
    currency), since it knows things like the country. Without one, ``EVT0042 <name>``.
    """
    path = getattr(settings, 'FUNDS_ACCOUNT_NAME', '')
    name = import_string(path)(owner, currency) if path else f'{event_code(owner)} {owner}'
    return name[:100]


def _provider(provider_id: str) -> FundsProvider:
    provider = registry.get_provider(provider_id)
    if provider is None:
        raise LifecycleError(f'No funds provider called "{provider_id}" is configured.')
    return provider


def open_account_for(owner):
    """The open event account for a host object, or None."""
    return (
        FundAccount.objects
        .filter(kind=AccountKind.EVENT, is_active=True, owner_type=ContentType.objects.get_for_model(owner),
                owner_id=owner.pk)
        .first()
    )


def main_account(provider_id: str, currency: str) -> FundAccount:
    account = FundAccount.objects.filter(
        kind=AccountKind.MAIN, provider=provider_id, currency=currency, is_active=True,
    ).first()
    if account is None:
        raise LifecycleError(
            f'There is no main {currency} account for {provider_id}. Add one in the admin first '
            f'(kind "Main", the provider and its id for the main balance).',
        )
    return account


def _same_name(a: str, b: str) -> bool:
    return ' '.join(a.split()).casefold() == ' '.join(b.split()).casefold()


def _existing_jar(provider, label: str, currency: str):
    """
    The provider's own account of this name and currency, or None.

    A provider may hold two accounts with one name (Wise does), so the name is checked before a
    account is opened. A provider that cannot list its accounts is not checked. If it can but fails,
    nothing is opened: guessing could make the duplicate this exists to prevent.
    """
    if not provider.can('list_accounts'):
        return None
    try:
        listed = provider.list_accounts()
    except (NotSupported, ProviderError) as exc:
        raise LifecycleError(
            f'Could not check {provider.label} for an existing account called {label} ({exc}). '
            'Nothing was opened; try again.') from exc
    found = [a for a in listed if not a.standard and a.currency == currency and _same_name(a.label, label)]
    if len(found) > 1:
        raise LifecycleError(
            f'{provider.label} already has {len(found)} accounts called {label} '
            f'({", ".join(a.external_id for a in found)}). Remove or rename the extras there, then try again.')
    return found[0] if found else None


def open_account(owner, *, provider_id: str, currency: str, name: str = '') -> FundAccount:
    """
    Create the event account at the provider and record it. One open event account per event.

    If the provider already holds an account of that name and currency, that one is used and no second
    is created. The returned account has ``reused = True`` then. It is refused if the account is
    already recorded for something else, such as another event.
    """
    provider = _provider(provider_id)
    if not provider.can('create_accounts'):
        raise LifecycleError(f'{provider.label} cannot open accounts. Add the account by hand in the admin.')
    owner_type = ContentType.objects.get_for_model(owner)
    with transaction.atomic():
        # The owner is locked, since before the first account there is no account row to lock.
        type(owner)._default_manager.select_for_update().get(pk=owner.pk)
        existing = list(FundAccount.objects.filter(
            kind=AccountKind.EVENT, is_active=True, owner_type=owner_type, owner_id=owner.pk))
        if existing:
            raise LifecycleError(f'{owner} already has an open account ({existing[0].label}).')
        label = name or jar_name(owner, currency)
        present = _existing_jar(provider, label, currency)
        if present is not None:
            return _adopt(owner, owner_type, provider_id, currency, label, present)
        # A fresh key each time: a key built from row ids repeats on another Marvin using the same
        # provider profile, or after the jar is deleted there, and Wise then replays the old reply.
        # The name check above is what stops a second jar after a lost reply.
        key = f'event-jar:{uuid.uuid4()}'
        try:
            made = provider.create_account(label, currency, idempotency_key=key)
        except NotSupported as exc:
            raise LifecycleError(str(exc)) from exc
        except ProviderError as exc:
            raise LifecycleError(f'{provider.label} could not open the account: {exc}') from exc
        if not made.usable:
            raise LifecycleError(f'{provider.label} says the new account cannot be used through the API.')
        account = FundAccount.objects.create(
            label=label, kind=AccountKind.EVENT, currency=currency, provider=provider_id,
            external_id=made.external_id, owner_type=owner_type, owner_id=owner.pk,
        )
        account.reused = False
        return account


def _adopt(owner, owner_type, provider_id: str, currency: str, label: str, present) -> FundAccount:
    """Record (or reopen) the account the provider already has under this name, for this event."""
    row = FundAccount.objects.select_for_update().filter(provider=provider_id, external_id=present.external_id).first()
    if row is None:
        if present.balance:
            # Marvin's ledger would start at zero and disagree with the provider from the first day.
            raise LifecycleError(
                f'{label} already exists at the provider and holds {present.balance} {currency}. '
                'Empty it there, or give this event a different name.')
        row = FundAccount.objects.create(
            label=label, kind=AccountKind.EVENT, currency=currency, provider=provider_id,
            external_id=present.external_id, owner_type=owner_type, owner_id=owner.pk,
        )
    elif row.kind == AccountKind.EVENT and row.owner_type_id == owner_type.pk and row.owner_id == owner.pk:
        # This event's own account from an earlier opening, closed since: use it again.
        row.is_active = True
        row.save(update_fields=['is_active'])
    else:
        raise LifecycleError(
            f'The account called {label} at the provider is already used for {row.label} '
            f'({row.get_kind_display()}). Give this event a different name, or close that one first.')
    row.reused = True
    return row


def _record_pair(source: FundAccount, target: FundAccount, amount: Decimal, movement_id: str,
                 description: str) -> None:
    now = timezone.now()
    common = dict(
        amount=amount, currency=source.currency, status=EntryStatus.MOVED, source=EntrySource.MANUAL,
        matched_by='Movement between accounts', occurred_at=now, movement_id=movement_id,
    )
    LedgerEntry.objects.create(
        account=source, direction=Direction.OUT, description=f'{description} to {target.label}', **common)
    LedgerEntry.objects.create(
        account=target, direction=Direction.IN, description=f'{description} from {source.label}', **common)


def move(source: FundAccount, target: FundAccount, amount: Decimal, *, description: str,
         moved_by_hand: bool = False, movement_id: str = '') -> str:
    """
    Move money between two of our accounts and record both halves. Returns the movement id.

    Same provider and same currency only (a conversion is T9). A provider that cannot move money
    (the manual one) needs ``moved_by_hand=True``: finance did it at the bank and is recording it.
    Pass the ``movement_id`` of a failed attempt to retry it safely.
    """
    amount = Decimal(amount)
    if amount <= 0:
        raise LifecycleError('The amount must be more than zero.')
    if source.pk == target.pk:
        raise LifecycleError('Source and target are the same account.')
    if source.currency != target.currency:
        raise LifecycleError('Moving between currencies is not supported yet.')
    if source.provider != target.provider:
        raise LifecycleError('Both accounts must be at the same provider.')
    movement_id = movement_id or uuid.uuid4().hex
    with transaction.atomic():
        # Lock both accounts, always in the same order, so two moves cannot overdraw one.
        locked = {a.pk: a for a in FundAccount.objects.select_for_update().filter(pk__in=[source.pk, target.pk]).order_by('pk')}
        source, target = locked[source.pk], locked[target.pk]
        if LedgerEntry.objects.filter(movement_id=movement_id).exists():
            return movement_id  # already recorded; a repeat is harmless
        if source.balance < amount and source.kind != AccountKind.MAIN:
            raise LifecycleError(f'{source.label} holds {source.balance} {source.currency}, less than {amount}.')
        provider = _provider(source.provider) if source.provider else None
        if provider and provider.can('move'):
            try:
                provider.move(source.external_id, target.external_id, amount, source.currency,
                              idempotency_key=movement_id)
            except ProviderError as exc:
                raise LifecycleError(f'{provider.label} did not move the money: {exc}') from exc
        elif not moved_by_hand:
            raise LifecycleError(
                'This provider cannot move money. Move it at the bank, then record it here as "moved by hand".')
        _record_pair(source, target, amount, movement_id, description)
    return movement_id


def fund_account(account: FundAccount, amount: Decimal, *, moved_by_hand: bool = False,
                 movement_id: str = '') -> str:
    """Put money into an event's account from the main balance."""
    if account.kind != AccountKind.EVENT or not account.is_active:
        raise LifecycleError('Only an open event account can be funded.')
    main = main_account(account.provider, account.currency)
    return move(main, account, amount, description='Funding', moved_by_hand=moved_by_hand,
                movement_id=movement_id)


def return_excess(account: FundAccount, *, moved_by_hand: bool = False, movement_id: str = '') -> Decimal:
    """
    Send back to the main account the money finance funded beyond the event's budget. Returns the
    amount. Donations are never returned: only the excess funding caused, and never more than is held.
    """
    from funds import budget

    if account.kind != AccountKind.EVENT or not account.is_active:
        raise LifecycleError('Only an open event account can have excess returned.')
    here = budget.position(account)
    if here is None:
        raise LifecycleError('This account has no budget to compare with.')
    if here.funding_excess <= 0:
        raise LifecycleError('Nothing to return: the account is not over its budget because of funding.')
    main = main_account(account.provider, account.currency)
    move(account, main, here.funding_excess, description='Excess over budget returned',
         moved_by_hand=moved_by_hand, movement_id=movement_id)
    return here.funding_excess


def close_blockers(owner) -> list[str]:
    """Reasons the host gives for not closing yet. Empty when it can be closed."""
    reasons: list[str] = []
    for path in getattr(settings, 'FUNDS_CLOSE_CHECKS', []):
        reasons.extend(import_string(path)(owner))
    return reasons


def close_account(account: FundAccount, *, moved_by_hand: bool = False, movement_id: str = '') -> Decimal:
    """
    Close an event's account: refuse while the host has open payments, money is held in it or a
    donation is still on its way to it, sweep what is left back to the main balance, then mark it
    closed. Returns the amount swept.
    """
    from funds import sweep

    if account.kind != AccountKind.EVENT or not account.is_active:
        raise LifecycleError('Only an open event account can be closed.')
    owner = account.owner
    if owner is not None:
        reasons = close_blockers(owner)
        if reasons:
            raise LifecycleError('Not closed: ' + '; '.join(reasons))
    if account.entries.filter(direction=Direction.IN, status=EntryStatus.HELD, reversals__isnull=True).exists():
        raise LifecycleError('Not closed: money in this account is still held and must be assigned first.')
    coming = next((entry for entry in sweep.pending() if entry.allocated_to_id == account.pk), None)
    if coming:
        raise LifecycleError(f'Not closed: a donation of {coming.amount} {coming.currency} for this account is still '
                             f'in {coming.account.label}. Move it here first with "manage.py funds_sweep".')
    if reconcile.open_disagreement(account) is not None:
        raise LifecycleError(
            'Not closed: the ledger disagrees with the provider. Correct it on the Reconciliation tab first.')
    left = account.balance
    if left < 0:
        raise LifecycleError(f'Not closed: the account is overdrawn by {-left} {account.currency}.')
    with transaction.atomic():
        if left > 0:
            main = main_account(account.provider, account.currency)
            move(account, main, left, description='Swept back at close', moved_by_hand=moved_by_hand,
                 movement_id=movement_id)
        account = FundAccount.objects.select_for_update().get(pk=account.pk)
        account.is_active = False
        account.save(update_fields=['is_active'])
    return left


def main_candidates(provider_id: str) -> list:
    """The provider's own main balances that are not set up here yet and whose currency has no main account."""
    provider = _provider(provider_id)
    try:
        listed = provider.list_accounts()
    except NotSupported as exc:
        raise LifecycleError(str(exc)) from exc
    except ProviderError as exc:
        raise LifecycleError(f'{provider.label} could not list its balances: {exc}') from exc
    known = set(FundAccount.objects.filter(provider=provider_id).values_list('external_id', flat=True))
    have = set(FundAccount.objects.filter(
        kind=AccountKind.MAIN, provider=provider_id, is_active=True).values_list('currency', flat=True))
    return [a for a in listed if a.standard and a.external_id not in known and a.currency not in have]


def set_main_account(provider_id: str, external_id: str) -> FundAccount:
    """
    Record one of the provider's main balances as the main account for its currency.

    The balance is read back from the provider, never taken from the request, so only a real main
    balance can be chosen and its currency is the provider's word. One main account per currency.
    """
    existing = FundAccount.objects.filter(provider=provider_id, external_id=external_id).first()
    if existing is not None:
        if existing.kind == AccountKind.MAIN and existing.is_active:
            return existing
        raise LifecycleError(f'{existing.label} already uses that balance and is not a main account.')
    chosen = next((a for a in main_candidates(provider_id) if a.external_id == external_id), None)
    if chosen is None:
        raise LifecycleError(
            'That is not one of the provider\'s main balances, or its currency already has a main account.')
    return FundAccount.objects.create(
        label=f'Main {chosen.currency}', kind=AccountKind.MAIN, currency=chosen.currency,
        provider=provider_id, external_id=chosen.external_id,
    )
