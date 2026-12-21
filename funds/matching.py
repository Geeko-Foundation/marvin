"""
Decide which event an incoming payment belongs to. Pure rules, no provider code.

A payment is attributed only when the evidence agrees; anything else is held in suspense and a
person decides. Nothing is guessed.

- **Pool account:** the account must have been assigned to an event at the moment the payment
  arrived (``InboundAssignment``), and the payment's reference must name that same event.
  Arriving after the assignment ended (late) or with no or a different reference is held.
- **Shared intake account:** the reference must contain exactly one valid code, naming an event
  that has an open account.
- **Anywhere else** (an event account, the main balance, suspense): held.

A reference is ``EVT0042-7``: the event code and a check digit, so a mistyped one is rejected
rather than sent to another event. It is matched ignoring case, spaces, dashes, dots and
underscores, and may sit inside other text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from funds.models import AccountKind, FundAccount

CODE_PREFIX = 'EVT'
PK_DIGITS = 4
_CODE = re.compile(rf'{CODE_PREFIX}(\d{{{PK_DIGITS}}})(\d)(?!\d)')
_IGNORED = re.compile(r'[\s\-_.]')


@dataclass(frozen=True)
class MatchResult:
    event_account: FundAccount | None
    rule: str       # what decided it, kept on the ledger row
    reason: str = ''


def check_digit(pk: int) -> int:
    """Luhn check digit of the zero-padded event number; catches a typo or swapped digits."""
    digits = [int(c) for c in f'{pk:0{PK_DIGITS}d}']
    total = 0
    # Double every second digit from the right, once the check digit is appended.
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:
            d *= 2
            d = d - 9 if d > 9 else d
        total += d
    return (10 - total % 10) % 10


def reference_for(owner) -> str:
    """The reference a donor writes for a host object (an event), such as ``EVT0042-7``."""
    if owner.pk >= 10 ** PK_DIGITS:
        raise ValueError(f'{owner} has a number too large for a payment reference.')
    return f'{CODE_PREFIX}{owner.pk:0{PK_DIGITS}d}-{check_digit(owner.pk)}'


def codes_in(text: str) -> set[int]:
    """Host numbers named by valid codes in free text. A code with a wrong check digit is ignored."""
    found = set()
    for number, check in _CODE.findall(_IGNORED.sub('', (text or '').upper())):
        if check_digit(int(number)) == int(check):
            found.add(int(number))
    return found


def _open_event_accounts(pk: int, owner_type_id: int | None = None) -> list[FundAccount]:
    accounts = FundAccount.objects.filter(kind=AccountKind.EVENT, is_active=True, owner_id=pk)
    if owner_type_id is not None:
        accounts = accounts.filter(owner_type_id=owner_type_id)
    return list(accounts)


def match(account: FundAccount, occurred_at: datetime, reference: str) -> MatchResult:
    """Attribute a payment that arrived in ``account`` at ``occurred_at`` with ``reference``."""
    codes = codes_in(reference)

    if account.kind == AccountKind.POOL:
        assignment = (
            account.assignments.filter(valid_from__lte=occurred_at, valid_until__gte=occurred_at)
            .order_by('-valid_from').first()
        )
        if assignment is None:
            return MatchResult(None, '', 'Arrived when this account was not assigned to an event (late or unassigned)')
        if not codes:
            return MatchResult(None, '', 'No event reference on the payment')
        if codes != {assignment.owner_id}:
            return MatchResult(None, '', 'The reference does not agree with the event this account was assigned to')
        events = _open_event_accounts(assignment.owner_id, assignment.owner_type_id)
        if len(events) != 1:
            return MatchResult(None, '', 'The assigned event has no single open account')
        return MatchResult(events[0], 'Account, window and reference agree')

    if account.kind == AccountKind.SHARED_INTAKE:
        if not codes:
            return MatchResult(None, '', 'No valid event reference on the payment')
        if len(codes) > 1:
            return MatchResult(None, '', 'The reference names more than one event')
        events = _open_event_accounts(next(iter(codes)))
        if len(events) != 1:
            return MatchResult(None, '', 'The reference names an event with no single open account')
        return MatchResult(events[0], 'Reference on shared intake')

    return MatchResult(None, '', 'Arrived in an account that is not an inbound account')
