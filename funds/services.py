"""Read-only questions other apps may ask `funds`. The host never touches the ledger directly."""

from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db.models import Sum

from funds import registry
from funds.models import AccountKind, Direction, FundAccount


def event_account(owner):
    """The open event account for a host object (an event), or None."""
    return (
        FundAccount.objects
        .filter(kind=AccountKind.EVENT, owner_type=ContentType.objects.get_for_model(owner), owner_id=owner.pk)
        .order_by('-is_active', '-pk')
        .first()
    )


def event_balance(owner):
    """(account, balance) for a host object, or (None, None) when it has no account yet."""
    account = event_account(owner)
    if account is None:
        return None, None
    totals = dict(account.entries.values_list('direction').annotate(total=Sum('amount')))
    return account, totals.get(Direction.IN, Decimal('0')) - totals.get(Direction.OUT, Decimal('0'))


def main_account_gaps():
    """
    Plain-language warnings about missing main accounts, for finance.

    Funding an event's account and sweeping it back both move money to or from the main balance, so
    a provider that holds event money needs an active main account in each currency its event
    accounts use. Providers that cannot move money (the manual one) never need one.
    """
    gaps = []
    for provider in registry.get_all_providers():
        if not (provider.can('move') and provider.can('create_accounts')):
            continue
        mains = set(FundAccount.objects.filter(
            kind=AccountKind.MAIN, provider=provider.provider_id, is_active=True,
        ).values_list('currency', flat=True))
        needed = set(FundAccount.objects.filter(
            kind=AccountKind.EVENT, provider=provider.provider_id, is_active=True,
        ).values_list('currency', flat=True))
        how = 'Set it up with "Set up event funding" on the Funding page, or on the Main accounts tab.'
        for currency in sorted(needed - mains):
            gaps.append(
                f'There is no main {currency} account for {provider.label}, so event accounts in {currency} '
                f'cannot be funded or swept back. {how}'
            )
        if not mains and not needed:
            gaps.append(f'No main account is set up for {provider.label}, so event accounts cannot be funded. {how}')
    return gaps
