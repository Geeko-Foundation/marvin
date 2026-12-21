"""
Subscribing Marvin to Wise's webhooks.

Wise only sends a notification to a subscription, one event type each, so Marvin's four events are
four subscriptions. Everything here is Wise-only; the ``wise_subscribe`` command is a thin wrapper.

The paths below (``/2026Q4/profiles/{id}/subscriptions``) are Wise's versioned profile-level ones (they replace the older ``/v3`` paths).
Wise's current docs describe creating them but I could not confirm the list and delete paths from
them, so a refusal is reported as Wise said it and nothing is retried.
"""

from urllib.parse import urlsplit

from payments.gateways.wise_api import API_PATH, WiseApiError

# What Marvin acts on (payments/views.py wise_webhook and funds notifications).
EVENTS = (
    'transfers#state-change',
    'incoming-transfer#credited',
    'balances#update',
    'account-details-payment#state-change',
)
SCHEMA_VERSION = '4.0.0'
NAME_PREFIX = 'Marvin: '


def check_url(url: str) -> str:
    """The callback URL if Wise would accept it, else a ValueError saying why."""
    parts = urlsplit(url or '')
    host = parts.hostname or ''
    problems = []
    if parts.scheme != 'https':
        problems.append('must start with https://')
    if parts.port is not None:
        problems.append('must not include a port number')
    if parts.query or parts.fragment:
        problems.append('must not include query arguments')
    if parts.username or parts.password:
        problems.append('must not include credentials')
    if not host or host == 'localhost' or host.replace('.', '').isdigit() or ':' in host or '.' not in host:
        problems.append('must be a public domain name, not localhost or an IP address')
    if problems:
        raise ValueError('Wise will not accept ' + url + ': ' + '; '.join(problems) + '.')
    return url


class Subscriptions:
    """Profile-level webhook subscriptions through a ``WiseApiClient``."""

    def __init__(self, client):
        self.client = client

    @property
    def _base(self) -> str:
        return f'{API_PATH}/profiles/{self.client.resolve_profile_id()}/subscriptions'

    def existing(self) -> list:
        data = self.client._request('GET', self._base)
        if not isinstance(data, list):
            raise WiseApiError('Unexpected subscriptions response', payload={'response': data})
        return data

    def plan(self, url: str) -> list:
        """``[(event, 'exists' | 'create', subscription or None)]`` for every event Marvin needs."""
        have = self.existing()
        result = []
        for event in EVENTS:
            found = next((s for s in have if s.get('trigger_on') == event
                          and (s.get('delivery') or {}).get('url') == url), None)
            result.append((event, 'exists' if found else 'create', found))
        return result

    def create(self, event: str, url: str) -> dict:
        body = {
            'name': f'{NAME_PREFIX}{event}',
            'trigger_on': event,
            'delivery': {'version': SCHEMA_VERSION, 'url': url},
        }
        data = self.client._request('POST', self._base, body)
        return data if isinstance(data, dict) else {}

    def delete(self, subscription_id: str) -> None:
        self.client._request('DELETE', f'{self._base}/{subscription_id}')
