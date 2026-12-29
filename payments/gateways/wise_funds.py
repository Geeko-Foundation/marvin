"""
Wise as a funds provider: event accounts (Wise calls them jars), receiving account details, movements and incoming payments.

An event account is a Wise ``SAVINGS`` balance (Wise calls it a jar) (a STANDARD balance is one per currency, so event accounts cannot
be standard ones). Money in an event account can be moved through the API only while its ``investmentState``
is ``NOT_INVESTED``, so this provider refuses anything else.

Checked against https://docs.wise.com/api-reference and run against the Wise sandbox on 2026-12-15
(todo T16). Confirmed in the sandbox: creating a SAVINGS jar, replaying the same
``X-idempotence-uuid`` returns the same jar, reading ``investmentState`` (``NOT_INVESTED``), and a
same-currency movement from a standard balance to a jar (a repeated key moves money once). Not
working or not confirmed there:

* **Receiving details for a jar.** ``bank-details`` answered 404 on the legacy paths and 400 on the
  versioned ones, so it is not available to this token. ``account-details-orders`` takes only a
  currency (it serves the standard balance) and stayed ``PENDING_USER`` for verification even after
  the simulated verification; creating an order returned a 500. So no jar has been given its own
  details, and per-jar IBANs cannot be relied on. ``order_receiving_details`` is untested.
  Details that exist already can be read, though (sandbox, 2026-12-28): ``/v1/.../account-details`` names the
  balance each set pays into. There only main balances have any, so a jar with its own is unproven.
* **Renaming a jar** is not in Wise's documentation. The sandbox accepts it on the ``/v4`` path only
  (2026-12-28: the name changes and nothing else), so callers must cope with a refusal.
* **Statements are SCA protected.** Both the legacy and the versioned path answered 403 with
  ``x-2fa-approval-result: REJECTED`` for this personal token, so ``list_incoming`` does not work
  here. The incoming-transfer fetch is the only route to a payer's reference.
* **The fetch itself** (``/2026Q4/incoming-transfers/{id}``) is served on the sandbox host (the
  versioned balance and order calls work there), but no real incoming transfer could be created
  without receiving details, so its reply is unseen.
* **Webhooks** need a public URL, so they were not exercised.
* Cross-currency movements (a quote with ``payOut: BALANCE``, user token only).

It reads the token and profile through ``wise_api.get_wise_client`` like the payment gateway does.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.utils.dateparse import parse_datetime

from funds.base import BalanceChange, Conversion, FundsProvider, IncomingPayment, NotSupported, ProviderAccount, ProviderError
from payments.gateways.wise_api import API_PATH, WiseApiError, get_wise_client

logger = logging.getLogger('marvin.wise')

# ``incoming-transfer#credited`` carries only an id, so the payment is fetched from Wise. The other two
# only say something moved, so they prompt a best-effort re-read of the statement.
CREDITED_EVENT = 'incoming-transfer#credited'
REFRESH_EVENTS = frozenset({'account-details-payment#state-change', 'balances#update'})
NOTIFICATION_EVENTS = REFRESH_EVENTS | {CREDITED_EVENT}
# Statement credits that count as money from outside. Widen after T16 if routes show other types.
INCOMING_TYPES = frozenset({'DEPOSIT'})
JAR_TYPE = 'SAVINGS'
USABLE_STATE = 'NOT_INVESTED'
_IDEMPOTENCY_NAMESPACE = uuid.UUID('6f1c2f0e-6d7a-4b52-9d0e-3b1e8f6a9c11')


def _idempotence_uuid(key: str) -> str:
    """
    A stable UUID for a caller's key, since Wise wants one and a retry must send the same.

    Wise refuses anything but a version 4 UUID ("UUID must be randomly generated"), so the same key
    always maps to the same value, but the bytes are stamped as version 4 instead of version 5.
    """
    return str(uuid.UUID(bytes=uuid.uuid5(_IDEMPOTENCY_NAMESPACE, key).bytes, version=4))


def _decimal(value, what: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ProviderError(f'Wise sent an unreadable {what}: {value!r}.') from None


class WiseFundsProvider(FundsProvider):
    provider_id = 'wise'
    label = 'Wise'
    capabilities = frozenset({'create_accounts', 'receive_payments', 'move', 'statements', 'convert', 'list_accounts'})

    def __init__(self, client=None):
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = get_wise_client()
        return self._client

    def _call(self, method, path, payload=None, **kwargs):
        try:
            return self.client._request(method, path, payload, **kwargs)
        except WiseApiError as exc:
            raise ProviderError(str(exc)) from exc

    def _profile(self) -> str:
        try:
            return self.client.resolve_profile_id()
        except WiseApiError as exc:
            raise ProviderError(str(exc)) from exc

    # ---- accounts ------------------------------------------------------------------------

    @staticmethod
    def _account(data: dict, receiving_details: str = '') -> ProviderAccount:
        amount = data.get('amount') or data.get('cashAmount') or {}
        currency = data.get('currency') or amount.get('currency') or ''
        state = data.get('investmentState', USABLE_STATE)
        return ProviderAccount(
            external_id=str(data['id']), label=data.get('name') or '', currency=currency,
            balance=_decimal(amount.get('value', 0), 'balance'), usable=(state == USABLE_STATE),
            receiving_details=receiving_details, standard=(data.get('type') == 'STANDARD'),
        )

    def get_account(self, external_id):
        data = self._call('GET', f'{API_PATH}/profiles/{self._profile()}/balances/{external_id}')
        if not isinstance(data, dict) or 'id' not in data:
            raise ProviderError(f'Wise returned no balance {external_id}.')
        return self._account(data)

    def list_accounts(self):
        data = self._call('GET', f'{API_PATH}/profiles/{self._profile()}/balances?types=STANDARD,SAVINGS')
        if not isinstance(data, list):
            raise ProviderError('Wise returned no list of balances.')
        return [self._account(item) for item in data if isinstance(item, dict) and 'id' in item]

    def create_account(self, label, currency, *, receives_payments=False, idempotency_key=''):
        key = idempotency_key or f'create:{label}:{currency}'
        data = self._call(
            'POST', f'{API_PATH}/profiles/{self._profile()}/balances',
            {'currency': currency, 'type': JAR_TYPE, 'name': label},
            extra_headers={'X-idempotence-uuid': _idempotence_uuid(key)},
        )
        if not isinstance(data, dict) or 'id' not in data:
            raise ProviderError('Wise did not return the new account.')
        details = ''
        if receives_payments:
            details = self.order_receiving_details(str(data['id']), currency)
        return self._account(data, receiving_details=details)

    def receiving_details_for(self, external_id, currency):
        return self.issued_details().get(str(external_id)) or self.order_receiving_details(str(external_id), currency)

    def issued_details(self):
        data = self._call('GET', f'/v1/profiles/{self._profile()}/account-details')
        if not isinstance(data, list):
            raise ProviderError('Wise returned no list of account details.')
        found = {}
        for item in data:
            if item.get('status') != 'ACTIVE' or item.get('deprecated'):
                continue   # only an example of what could be ordered, or replaced by newer details
            lines = {}   # local details first; the international ones add what is missing, such as the BIC
            for option in item.get('receiveOptions') or []:
                for detail in option.get('details') or []:
                    if detail.get('body') and not detail.get('hidden'):
                        lines.setdefault(detail.get('type'), f'{detail.get("title")}: {" ".join(detail["body"].split())}')
            if lines:
                found[str(item.get('balanceId'))] = '; '.join(lines.values())
        return found

    def rename_account(self, external_id, label):
        self._call('PATCH', f'/v4/profiles/{self._profile()}/balances/{external_id}', {'name': label})
        if self.get_account(external_id).label != label:
            raise ProviderError('Wise kept the old name.')

    def order_receiving_details(self, balance_id: str, currency: str) -> str:
        """
        Ask Wise for account details that pay into one account, and return them as text.

        Uses ``bank-details`` with ``targetAccountId``, the only documented call that targets a
        specific balance. Wise support has to enable it, and it needs a user token, not a personal
        one. The docs do not say a SAVINGS balance is accepted (T16), so a refusal is reported plainly.
        """
        try:
            data = self._call('POST', f'{API_PATH}/profiles/{self._profile()}/bank-details', {'targetAccountId': int(balance_id)})
        except ProviderError as exc:
            raise ProviderError(
                f'Wise would not issue account details for balance {balance_id} ({exc}). '
                'This call must be enabled by Wise support and may not accept a savings balance.',
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError('Wise returned no account details.')
        parts = []
        local = data.get('localDetails') or {}
        for label, key in (('Sort code', 'sortCode'), ('Account number', 'accountNumber'), ('Routing number', 'routingNumber')):
            if local.get(key):
                parts.append(f'{label}: {local[key]}')
        international = data.get('internationalDetails') or {}
        for label, key in (('IBAN', 'iban'), ('SWIFT/BIC', 'swiftCode')):
            if international.get(key):
                parts.append(f'{label}: {international[key]}')
        if not parts:
            raise ProviderError('Wise issued account details but none could be read from the reply.')
        return '; '.join(parts)

    # ---- movements -----------------------------------------------------------------------

    def move(self, source_id, target_id, amount, currency, *, idempotency_key):
        if not idempotency_key:
            raise ProviderError('A movement needs an idempotency key, so a retry cannot move money twice.')
        source, target = self.get_account(source_id), self.get_account(target_id)
        for account in (source, target):
            if not account.usable:
                raise ProviderError(
                    f'Wise balance {account.external_id} is not {USABLE_STATE}, so it cannot be used through the API.',
                )
        if not (source.currency == target.currency == currency):
            # A conversion needs a quote; that arrives with the sweep (T9) once confirmed (T16).
            raise NotSupported('Moving between currencies is not supported yet.')
        data = self._call(
            'POST', f'{API_PATH}/profiles/{self._profile()}/balance-movements',
            {
                'amount': {'value': str(amount), 'currency': currency},
                'sourceBalanceId': int(source_id), 'targetBalanceId': int(target_id),
            },
            extra_headers={'X-idempotence-uuid': _idempotence_uuid(f'move:{idempotency_key}')},
        )
        if not isinstance(data, dict) or 'id' not in data:
            raise ProviderError('Wise did not confirm the movement.')
        return str(data['id'])

    def convert(self, source_id, target_id, amount, source_currency, target_currency, *, idempotency_key):
        """
        Convert between two of our accounts: a quote with ``payOut: BALANCE``, then a balance movement.

        Wise's docs list the quote call for a user token only, so a personal token may be refused;
        that is reported as a ProviderError and the sweep leaves the money where it is. Unproven
        until run in production (T16). The movement is keyed, so a retry cannot convert twice.
        """
        if not idempotency_key:
            raise ProviderError('A conversion needs an idempotency key, so a retry cannot convert twice.')
        for account in (self.get_account(source_id), self.get_account(target_id)):
            if not account.usable:
                raise ProviderError(
                    f'Wise balance {account.external_id} is not {USABLE_STATE}, so it cannot be used through the API.',
                )
        profile = self._profile()
        quote = self._call(
            'POST', f'{API_PATH}/profiles/{profile}/quotes',
            {'sourceCurrency': source_currency, 'targetCurrency': target_currency,
             'sourceAmount': float(amount), 'payOut': 'BALANCE'},
        )
        if not isinstance(quote, dict) or not quote.get('id'):
            raise ProviderError('Wise did not return a quote for the conversion.')
        data = self._call(
            'POST', f'{API_PATH}/profiles/{profile}/balance-movements',
            {'quoteId': quote['id'], 'sourceBalanceId': int(source_id), 'targetBalanceId': int(target_id)},
            extra_headers={'X-idempotence-uuid': _idempotence_uuid(f'convert:{idempotency_key}')},
        )
        if not isinstance(data, dict) or 'id' not in data:
            raise ProviderError('Wise did not confirm the conversion.')
        state = data.get('state')
        if state != 'COMPLETED':
            raise ProviderError(f'Wise conversion {data["id"]} is {state or "in an unknown state"}, not completed.')
        source, target = data.get('sourceAmount') or {}, data.get('targetAmount') or {}
        fees = data.get('feeAmounts') or []
        fee = None
        if fees and all(f.get('currency') == source_currency for f in fees):
            fee = sum((_decimal(f.get('value', 0), 'fee') for f in fees), Decimal('0'))
        return Conversion(
            external_id=str(data['id']),
            source_amount=_decimal(source.get('value'), 'source amount'), source_currency=source.get('currency') or source_currency,
            target_amount=_decimal(target.get('value'), 'target amount'), target_currency=target.get('currency') or target_currency,
            rate=_decimal(data.get('rate'), 'rate'), fee=fee,
        )

    # ---- reading incoming payments -------------------------------------------------------

    def list_incoming(self, account_external_id, since):
        account = self.get_account(account_external_id)
        end = datetime.now(dt_timezone.utc)
        start = since or datetime(2000, 1, 1, tzinfo=dt_timezone.utc)
        data = self._call(
            'GET',
            f'{API_PATH}/profiles/{self._profile()}/balance-statements/{account_external_id}/statement.json'
            f'?currency={account.currency}'
            f'&intervalStart={start.strftime("%Y-%m-%dT%H:%M:%S.000Z")}'
            f'&intervalEnd={end.strftime("%Y-%m-%dT%H:%M:%S.999Z")}&type=COMPACT',
        )
        payments = []
        for item in (data or {}).get('transactions', []) if isinstance(data, dict) else []:
            payment = self._payment(account_external_id, account.currency, item)
            if payment:
                payments.append(payment)
        return sorted(payments, key=lambda p: p.occurred_at)

    def _payment(self, account_id, account_currency, item):
        details = item.get('details') or {}
        value = _decimal((item.get('amount') or {}).get('value', 0), 'amount')
        if value <= 0 or details.get('type') not in INCOMING_TYPES:
            return None  # a debit, or a credit that is not from outside (such as one of our own movements)
        occurred = parse_datetime(item.get('date') or '')
        if occurred is None or not item.get('referenceNumber'):
            logger.warning('Wise statement row skipped: no date or reference number (%s)', item)
            return None
        return IncomingPayment(
            provider=self.provider_id, external_id=str(item['referenceNumber']), account_external_id=str(account_id),
            amount=value, currency=(item.get('amount') or {}).get('currency') or account_currency,
            occurred_at=occurred, payer_name=details.get('senderName') or '',
            payer_reference=details.get('paymentReference') or '', source='webhook',
        )

    def fetch_incoming(self, incoming_transfer_id: str) -> IncomingPayment:
        """
        Read one incoming transfer, the full record behind an ``incoming-transfer#credited`` event.

        ``external_id`` is Wise's ``reconciliationReference``, which equals the statement's
        ``referenceNumber``, so a payment seen both ways is recorded once. Falls back to the
        transfer's own id if Wise omits it.
        """
        data = self._call('GET', f'{API_PATH}/incoming-transfers/{incoming_transfer_id}')
        if not isinstance(data, dict) or not data.get('id') or not data.get('balanceId'):
            raise ProviderError(f'Wise returned no incoming transfer {incoming_transfer_id}.')
        credited = (data.get('amounts') or {}).get('credited') or {}
        occurred = parse_datetime(data.get('creditedTime') or '')
        if occurred is None or not credited.get('currency'):
            raise ProviderError(f'Incoming transfer {incoming_transfer_id} is missing its time or amount.')
        debtor = data.get('debtor') or {}
        return IncomingPayment(
            provider=self.provider_id,
            external_id=str(data.get('reconciliationReference') or data['id']),
            account_external_id=str(data['balanceId']),
            amount=_decimal(credited.get('value', 0), 'amount'), currency=credited['currency'],
            occurred_at=occurred, payer_name=debtor.get('name') or '',
            payer_reference=data.get('unstructuredReference') or data.get('endToEndId') or '',
            source='webhook',
        )

    # ---- notifications -------------------------------------------------------------------

    @staticmethod
    def _balance_change(data: dict, delivery_id: str):
        """The details a ``balances#update`` carries, or None if it lacks what a record needs."""
        direction = {'credit': 'in', 'debit': 'out'}.get(str(data.get('transaction_type') or '').lower())
        occurred = parse_datetime(str(data.get('occurred_at') or ''))
        try:
            amount = Decimal(str(data['amount']))
        except (KeyError, InvalidOperation, ValueError):
            return None
        if not (direction and occurred and data.get('balance_id') and data.get('currency')) or amount <= 0:
            return None
        try:
            after = Decimal(str(data['post_transaction_balance_amount']))
        except (KeyError, InvalidOperation, ValueError):
            after = None
        return BalanceChange(
            provider='wise', external_id=str(data['balance_id']), direction=direction, amount=amount,
            currency=str(data['currency']), occurred_at=occurred, balance_after=after,
            reference=str(data.get('transfer_reference') or ''), channel=str(data.get('channel_name') or ''),
            step_id=str(data.get('step_id') or ''), delivery_id=delivery_id,
        )

    @staticmethod
    def notification_actions(event: dict, delivery_id: str = '') -> dict:
        """
        What to do about a notification: ``{'fetch': [incoming transfer ids], 'refresh': [balance ids]}``.

        Empty when the event is not one we act on. A notification is only a prompt to look. The
        payment is read back from Wise, so a replayed or forged one cannot create money. A refresh
        of ``'*'`` means every account this provider holds.
        """
        kind = event.get('event_type')
        data = event.get('data') or {}
        if kind == CREDITED_EVENT:
            transfer_id = data.get('incoming_transfer_id')
            return {'fetch': [str(transfer_id)], 'refresh': []} if transfer_id else {'fetch': [], 'refresh': []}
        if kind in REFRESH_EVENTS:
            resource = data.get('resource') or {}
            # balances#update names the balance in balance_id; an account-details payment names it
            # in target_account_id and in resource.id.
            balance = data.get('balance_id') or data.get('target_account_id') or resource.get('id')
            actions = {'fetch': [], 'refresh': [str(balance)] if balance else ['*']}
            if kind == 'balances#update':
                change = WiseFundsProvider._balance_change(data, delivery_id)
                actions['changes'] = [change] if change else []
            return actions
        return {'fetch': [], 'refresh': []}
