"""
The "set up event funding" path in one place: what is done, what comes next.

Progress is read from the real state (a main account, the event's account, money in it), never kept
in a session, so a person can stop and come back, and anyone with access sees the same thing.
"""

from __future__ import annotations

from funds import lifecycle, registry
from funds.models import AccountKind, Direction, FundAccount


def funding_provider():
    """The provider that holds event money: the first that can open accounts and move money."""
    for provider in registry.get_all_providers():
        if provider.can('create_accounts') and provider.can('move'):
            return provider
    return None


def progress(owner, currency: str, provider_id: str, *, skipped_funding: bool = False) -> dict:
    """Where an event stands: the three steps, which is current, and what exists."""
    main = FundAccount.objects.filter(
        kind=AccountKind.MAIN, provider=provider_id, currency=currency, is_active=True).first()
    account = lifecycle.open_account_for(owner)
    funded = bool(account) and account.entries.filter(direction=Direction.IN).exists()
    steps = [
        {'key': 'main', 'title': 'Main account', 'done': main is not None},
        {'key': 'account', 'title': 'Event account', 'done': account is not None},
        {'key': 'fund', 'title': 'Fund it', 'done': funded or (account is not None and skipped_funding)},
    ]
    current = next((s['key'] for s in steps if not s['done']), 'summary')
    for step in steps:
        step['state'] = 'done' if step['done'] else ('current' if step['key'] == current else 'todo')
    return {
        'steps': steps, 'current': current, 'main': main, 'account': account, 'funded': funded,
        'complete': current == 'summary',
    }
