"""
An event account against the event's budget.

``funds`` does not know what a budget is. The host names a function in ``FUNDS_EVENT_BUDGET`` that
takes the event and returns ``(amount, currency)``, or None when it has none. With no hook, or a
budget in another currency than the account, nothing here compares anything.

Money in the account is of two kinds. *Funded* is what finance moved between the main account and
this one (net of anything returned). Everything else is *other*, chiefly donations. Being over budget
because of donations is good news and is only shown. Being over because finance funded more than the
budget is what is warned about and what can be returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings
from django.db.models import Sum
from django.utils.module_loading import import_string

from funds.models import AccountKind, Direction, FundAccount, LedgerEntry

ZERO = Decimal('0')


@dataclass(frozen=True)
class Position:
    budget: Decimal
    currency: str
    balance: Decimal
    funded: Decimal           # net moved in from the main account
    other: Decimal            # everything else held: donations and so on
    over: Decimal             # balance above budget, 0 if not over
    funding_excess: Decimal   # the part of ``over`` caused by funding: what can be returned
    room: Decimal             # budget not yet covered by the balance, 0 if covered

    @property
    def donation_excess(self) -> Decimal:
        return self.over - self.funding_excess


def event_budget(owner):
    """``(amount, currency)`` from the host, or None."""
    path = getattr(settings, 'FUNDS_EVENT_BUDGET', '')
    if not path or owner is None:
        return None
    return import_string(path)(owner)


def _net(entries) -> Decimal:
    totals = dict(entries.values_list('direction').annotate(total=Sum('amount')))
    return totals.get(Direction.IN, ZERO) - totals.get(Direction.OUT, ZERO)


def position(account: FundAccount) -> Position | None:
    """Where an event account stands against its budget, or None when it cannot be told."""
    if account.kind != AccountKind.EVENT:
        return None
    found = event_budget(account.owner)
    if not found or found[0] is None or str(found[1]).upper() != account.currency:
        return None
    budget = Decimal(found[0])
    entries = account.entries.all()
    balance = _net(entries)
    mains = LedgerEntry.objects.filter(account__kind=AccountKind.MAIN).exclude(movement_id='').values('movement_id')
    funded = _net(entries.filter(movement_id__in=mains))
    over = max(balance - budget, ZERO)
    funding_excess = min(max(funded - budget, ZERO), over)
    return Position(budget=budget, currency=account.currency, balance=balance, funded=funded,
                    other=balance - funded, over=over, funding_excess=funding_excess,
                    room=max(budget - balance, ZERO))


def fund_warning(account: FundAccount, amount: Decimal) -> str:
    """Words for finance if funding ``amount`` would take the account above its budget, else ''."""
    here = position(account)
    if here is None or here.balance + amount <= here.budget:
        return ''
    after = here.balance + amount
    return (f'This would take {account.label} to {after:.2f} {account.currency}, '
            f'{after - here.budget:.2f} above its budget of {here.budget:.2f} '
            f'(it holds {here.balance:.2f} now).')
