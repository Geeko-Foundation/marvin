"""Read-only questions other apps may ask `funds`. The host never touches the ledger directly."""

from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db.models import Sum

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
