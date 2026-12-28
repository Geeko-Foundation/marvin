import base64
import json
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from funds import registry
from funds.base import NotSupported, ProviderError
from funds.models import AccountKind, BalanceEvent, EntryStatus, FundAccount, LedgerEntry
from payments.gateways.wise_api import WiseApiError
from payments.gateways.wise_funds import WiseFundsProvider, _idempotence_uuid
from payments.test_webhook import PUBLIC_PEM, sign


class FakeClient:
    """Stands in for WiseApiClient: records calls and answers from a table."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def resolve_profile_id(self):
        return '77'

    def _request(self, method, path, payload=None, *, extra_headers=None, allow_error=False):
        self.calls.append((method, path, payload, extra_headers))
        for (m, fragment), answer in self.answers.items():
            if m == method and fragment in path:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f'unexpected call {method} {path}')


def balance(id_, currency='EUR', value='100.00', state='NOT_INVESTED', name='jar'):
    return {'id': id_, 'currency': currency, 'type': 'SAVINGS', 'name': name,
            'amount': {'value': value, 'currency': currency}, 'investmentState': state}


class IdempotenceUuidTests(SimpleTestCase):
    def test_it_is_a_version_4_uuid_that_is_stable_per_key(self):
        import uuid
        for key in ('evt42', 'move:sweep-5', 'convert:x', 'event-jar:7:42:0'):
            value = uuid.UUID(_idempotence_uuid(key))
            self.assertEqual((value.version, value.variant), (4, uuid.RFC_4122))
            self.assertEqual(_idempotence_uuid(key), _idempotence_uuid(key))
        self.assertNotEqual(_idempotence_uuid('a'), _idempotence_uuid('b'))


class WiseJarTests(SimpleTestCase):
    def test_creates_a_savings_jar_with_a_stable_idempotency_key(self):
        client = FakeClient({('POST', '/balances'): balance(11, name='EVT0042 Conf')})
        provider = WiseFundsProvider(client)
        account = provider.create_account('EVT0042 Conf', 'EUR', idempotency_key='evt42')
        method, path, body, headers = client.calls[0]
        self.assertEqual((method, path), ('POST', '/2026Q4/profiles/77/balances'))
        self.assertEqual(body, {'currency': 'EUR', 'type': 'SAVINGS', 'name': 'EVT0042 Conf'})
        self.assertEqual(headers['X-idempotence-uuid'], _idempotence_uuid('evt42'))
        self.assertEqual(_idempotence_uuid('evt42'), _idempotence_uuid('evt42'))
        self.assertNotEqual(_idempotence_uuid('evt42'), _idempotence_uuid('evt43'))
        self.assertEqual((account.external_id, account.currency, account.usable), ('11', 'EUR', True))

    def test_a_jar_for_donations_asks_for_details_on_that_balance(self):
        client = FakeClient({
            ('POST', '/balances'): balance(12),
            ('POST', '/bank-details'): {
                'id': 'x', 'currency': 'EUR', 'active': True,
                'localDetails': None,
                'internationalDetails': {'iban': 'BE00 0000 0000 0000', 'swiftCode': 'TRWIBEB1', 'type': 'IBAN'},
            },
        })
        account = WiseFundsProvider(client).create_account('Pool EUR 1', 'EUR', receives_payments=True)
        self.assertEqual(account.receiving_details, 'IBAN: BE00 0000 0000 0000; SWIFT/BIC: TRWIBEB1')
        self.assertEqual(client.calls[1][:3], ('POST', '/2026Q4/profiles/77/bank-details', {'targetAccountId': 12}))

    def test_local_details_are_read_too(self):
        client = FakeClient({('POST', '/bank-details'): {
            'localDetails': {'sortCode': '12-34-56', 'accountNumber': '12345678'}, 'internationalDetails': None,
        }})
        self.assertEqual(
            WiseFundsProvider(client).order_receiving_details('3', 'GBP'),
            'Sort code: 12-34-56; Account number: 12345678',
        )

    def test_a_refused_order_says_support_may_need_to_enable_it(self):
        client = FakeClient({('POST', '/bank-details'): WiseApiError('forbidden', 403)})
        with self.assertRaisesMessage(ProviderError, 'enabled by Wise support'):
            WiseFundsProvider(client).order_receiving_details('3', 'EUR')

    def test_reads_which_balance_the_issued_details_pay_into(self):
        def details(*rows):
            return [{'type': t, 'title': title, 'body': body, 'hidden': hidden} for t, title, body, hidden in rows]
        client = FakeClient({('GET', '/account-details'): [
            {'status': 'ACTIVE', 'balanceId': 11, 'deprecated': False, 'receiveOptions': [
                {'type': 'LOCAL', 'details': details(('BANK_CODE', 'Sort code', '12-34-56', False),
                                                     ('ADDRESS', 'Bank address', '1 High Street\nLondon', False))},
                {'type': 'INTERNATIONAL', 'details': details(('BANK_CODE', 'Code', 'again', False), ('SWIFT_CODE', 'BIC', 'TRWIGB2L', False),
                                                             ('NOTE', 'Note', 'secret', True))}]},
            {'status': 'ACTIVE', 'balanceId': 12, 'deprecated': True, 'receiveOptions': [{'details': details(('IBAN', 'IBAN', 'old', False))}]},
            {'status': 'AVAILABLE', 'balanceId': -1, 'receiveOptions': [{'details': details(('IBAN', 'IBAN', 'example', False))}]},
        ]})
        wise = WiseFundsProvider(client)
        self.assertEqual(wise.issued_details(), {'11': 'Sort code: 12-34-56; Bank address: 1 High Street London; BIC: TRWIGB2L'})
        # Details that exist are used, not ordered again.
        self.assertIn('Sort code', wise.receiving_details_for('11', 'GBP'))
        self.assertEqual({c[0] for c in client.calls}, {'GET'})

    def test_renaming_uses_the_path_wise_accepts_and_checks_the_result(self):
        client = FakeClient({('PATCH', '/balances/5'): {'message': ''}, ('GET', '/balances/5'): balance(5, name='Pool EUR 02')})
        WiseFundsProvider(client).rename_account('5', 'Pool EUR 02')
        self.assertEqual(client.calls[0][:3], ('PATCH', '/v4/profiles/77/balances/5', {'name': 'Pool EUR 02'}))
        with self.assertRaisesMessage(ProviderError, 'kept the old name'):
            WiseFundsProvider(client).rename_account('5', 'Pool EUR 03')

    def test_reads_a_balance_and_flags_an_invested_jar_as_unusable(self):
        client = FakeClient({('GET', '/balances/5'): balance(5, value='42.10', state='INVESTED')})
        account = WiseFundsProvider(client).get_account('5')
        self.assertEqual(account.balance, Decimal('42.10'))
        self.assertFalse(account.usable)

    def test_wise_errors_become_provider_errors(self):
        client = FakeClient({('GET', '/balances/5'): WiseApiError('nope', 403)})
        with self.assertRaisesMessage(ProviderError, 'nope'):
            WiseFundsProvider(client).get_account('5')


class WiseMoveTests(SimpleTestCase):
    def answers(self, overrides=None):
        base = {
            ('GET', '/balances/1'): balance(1), ('GET', '/balances/2'): balance(2),
            ('POST', '/balance-movements'): {'id': 9001, 'state': 'COMPLETED'},
        }
        base.update(overrides or {})
        return base

    def test_moves_between_two_jars_once_per_key(self):
        client = FakeClient(self.answers())
        provider = WiseFundsProvider(client)
        movement = provider.move('1', '2', Decimal('25.00'), 'EUR', idempotency_key='sweep-T1')
        self.assertEqual(movement, '9001')
        method, path, body, headers = client.calls[-1]
        self.assertEqual(path, '/2026Q4/profiles/77/balance-movements')
        self.assertEqual(body, {'amount': {'value': '25.00', 'currency': 'EUR'}, 'sourceBalanceId': 1, 'targetBalanceId': 2})
        provider.move('1', '2', Decimal('25.00'), 'EUR', idempotency_key='sweep-T1')
        self.assertEqual(client.calls[-1][3], headers)  # a retry sends the same key to Wise

    def test_refuses_without_a_key(self):
        with self.assertRaises(ProviderError):
            WiseFundsProvider(FakeClient(self.answers())).move('1', '2', Decimal('1'), 'EUR', idempotency_key='')

    def test_refuses_an_invested_jar_and_makes_no_movement(self):
        client = FakeClient(self.answers({('GET', '/balances/2'): balance(2, state='INVESTED')}))
        with self.assertRaisesMessage(ProviderError, 'NOT_INVESTED'):
            WiseFundsProvider(client).move('1', '2', Decimal('1'), 'EUR', idempotency_key='k')
        self.assertFalse([c for c in client.calls if c[0] == 'POST'])

    def test_conversion_is_not_supported_yet(self):
        client = FakeClient(self.answers({('GET', '/balances/2'): balance(2, currency='CHF')}))
        with self.assertRaises(NotSupported):
            WiseFundsProvider(client).move('1', '2', Decimal('1'), 'EUR', idempotency_key='k')
        self.assertFalse([c for c in client.calls if c[0] == 'POST'])


class WiseStatementTests(SimpleTestCase):
    STATEMENT = {'transactions': [
        {'type': 'CREDIT', 'date': '2026-12-02T09:00:00.000Z', 'referenceNumber': 'TRANSFER-1',
         'amount': {'value': 500.0, 'currency': 'EUR'},
         'details': {'type': 'DEPOSIT', 'paymentReference': 'EVT0042-7', 'senderName': 'Acme GmbH'}},
        {'type': 'CREDIT', 'date': '2026-12-01T09:00:00.000Z', 'referenceNumber': 'CONV-1',
         'amount': {'value': 30.0, 'currency': 'EUR'}, 'details': {'type': 'CONVERSION'}},
        {'type': 'DEBIT', 'date': '2026-12-03T09:00:00.000Z', 'referenceNumber': 'OUT-1',
         'amount': {'value': -80.0, 'currency': 'EUR'}, 'details': {'type': 'TRANSFER'}},
        {'type': 'CREDIT', 'date': '2026-12-04T09:00:00.000Z', 'referenceNumber': '',
         'amount': {'value': 5.0, 'currency': 'EUR'}, 'details': {'type': 'DEPOSIT'}},
    ]}

    def provider(self):
        return WiseFundsProvider(FakeClient({
            ('GET', '/balances/5'): balance(5),
            ('GET', '/statement.json'): self.STATEMENT,
        }))

    def test_only_deposits_from_outside_count(self):
        payments = self.provider().list_incoming('5', datetime(2026, 11, 1, tzinfo=dt_timezone.utc))
        self.assertEqual([p.external_id for p in payments], ['TRANSFER-1'])
        got = payments[0]
        self.assertEqual((got.amount, got.currency, got.payer_name, got.payer_reference),
                         (Decimal('500.0'), 'EUR', 'Acme GmbH', 'EVT0042-7'))
        self.assertEqual(got.account_external_id, '5')

    def test_asks_for_the_interval_and_currency(self):
        provider = self.provider()
        provider.list_incoming('5', datetime(2026, 11, 1, tzinfo=dt_timezone.utc))
        path = provider.client.calls[-1][1]
        self.assertIn('/2026Q4/profiles/77/balance-statements/5/statement.json', path)
        self.assertIn('currency=EUR', path)
        self.assertIn('intervalStart=2026-11-01T00:00:00.000Z', path)


class IncomingTransferTests(SimpleTestCase):
    TRANSFER = {
        'id': '0b0f9a6e-1111-4222-8333-444455556666', 'profileId': 77, 'balanceId': '5',
        'accountDetailsId': '99', 'reconciliationReference': 'TRANSFER-1', 'state': 'CREDITED',
        'scheme': 'SEPA', 'creditedTime': '2026-12-02T09:00:00Z',
        'unstructuredReference': 'EVT0042-7', 'endToEndId': 'E2E-9',
        'amounts': {'credited': {'value': 500.0, 'currency': 'EUR'}, 'instructed': {'value': 500.0, 'currency': 'EUR'}},
        'debtor': {'name': 'Acme GmbH', 'account': {'number': 'DE00 1234'}},
    }

    def provider(self, transfer=None):
        return WiseFundsProvider(FakeClient({('GET', '/incoming-transfers/'): transfer or self.TRANSFER}))

    def test_reads_the_payer_reference_amount_and_balance(self):
        provider = self.provider()
        payment = provider.fetch_incoming(self.TRANSFER['id'])
        self.assertEqual(provider.client.calls[0][:2], ('GET', f'/2026Q4/incoming-transfers/{self.TRANSFER["id"]}'))
        self.assertEqual(
            (payment.account_external_id, payment.amount, payment.currency, payment.payer_name, payment.payer_reference),
            ('5', Decimal('500.0'), 'EUR', 'Acme GmbH', 'EVT0042-7'),
        )

    def test_is_recorded_under_the_statement_reference_so_both_routes_agree(self):
        self.assertEqual(self.provider().fetch_incoming('x').external_id, 'TRANSFER-1')
        statement_id = WiseStatementTests.STATEMENT['transactions'][0]['referenceNumber']
        self.assertEqual(statement_id, 'TRANSFER-1')

    def test_falls_back_to_the_end_to_end_id_and_the_transfer_id(self):
        bare = {k: v for k, v in self.TRANSFER.items() if k not in ('unstructuredReference', 'reconciliationReference')}
        payment = self.provider(bare).fetch_incoming('x')
        self.assertEqual((payment.payer_reference, payment.external_id), ('E2E-9', self.TRANSFER['id']))

    def test_an_unreadable_transfer_is_an_error(self):
        with self.assertRaises(ProviderError):
            self.provider({'id': 'x'}).fetch_incoming('x')


class NotificationParsingTests(SimpleTestCase):
    parse = staticmethod(WiseFundsProvider.notification_actions)
    NOTHING = {'fetch': [], 'refresh': []}

    def test_a_credited_event_is_fetched_by_its_incoming_transfer_id(self):
        event = {'event_type': 'incoming-transfer#credited', 'data': {'incoming_transfer_id': 'abc', 'occurred_at': 'x'}}
        self.assertEqual(self.parse(event), {'fetch': ['abc'], 'refresh': []})

    def test_balance_events_name_their_balance(self):
        update = {'event_type': 'balances#update', 'data': {'balance_id': 5, 'resource': {'id': 1}}}
        payin = {'event_type': 'account-details-payment#state-change', 'data': {'target_account_id': '6', 'resource': {'id': 6}}}
        self.assertEqual(self.parse(update)['refresh'], ['5'])
        self.assertEqual(self.parse(payin)['refresh'], ['6'])

    def test_a_balance_event_naming_nothing_means_every_jar(self):
        self.assertEqual(self.parse({'event_type': 'balances#update', 'data': {}})['refresh'], ['*'])

    def test_other_or_empty_events_are_not_ours(self):
        self.assertEqual(self.parse({'event_type': 'transfers#state-change', 'data': {}}), self.NOTHING)
        self.assertEqual(self.parse({'event_type': 'incoming-transfer#credited', 'data': {}}), self.NOTHING)
        self.assertEqual(self.parse({}), self.NOTHING)


@override_settings(WISE_WEBHOOK_PUBLIC_KEY=PUBLIC_PEM, USE_WISE=True, FUNDS_RECONCILE_SETTLE_SECONDS=0,
                   FUNDS_PROVIDERS=['payments.gateways.wise_funds.WiseFundsProvider'])
class WiseFundsWebhookTests(TestCase):
    CREDITED = {'event_type': 'incoming-transfer#credited', 'data': {'incoming_transfer_id': 'abc', 'occurred_at': 'x'}}
    BALANCE = {'event_type': 'balances#update', 'data': {'balance_id': 5}}

    def setUp(self):
        registry.reset()
        self.addCleanup(registry.reset)
        self.jar = FundAccount.objects.create(
            label='Pool EUR 1', kind=AccountKind.POOL, currency='EUR', provider='wise', external_id='5',
        )
        self.use({
            ('GET', '/incoming-transfers/'): IncomingTransferTests.TRANSFER,
            ('GET', '/balances/5'): balance(5),
            ('GET', '/statement.json'): WiseStatementTests.STATEMENT,
        })

    def use(self, answers):
        registry.register_provider(WiseFundsProvider(FakeClient(answers)))
        registry._loaded = True

    def post(self, event, signature=None):
        body = json.dumps(event).encode()
        return self.client.post(
            reverse('payments:wise_webhook'), data=body, content_type='application/json',
            headers={'x-signature-sha256': signature or sign(body)},
        )

    def test_a_credited_notification_records_the_payment_with_its_reference(self):
        self.assertEqual(self.post(self.CREDITED).json(), {'status': 'ok', 'recorded': 1})
        entry = LedgerEntry.objects.get()
        self.assertEqual((entry.account, entry.external_id, entry.status), (self.jar, 'TRANSFER-1', EntryStatus.HELD))
        self.assertEqual((entry.payer_reference, entry.payer_name), ('EVT0042-7', 'Acme GmbH'))

    def test_the_same_payment_seen_by_notification_and_by_statement_is_recorded_once(self):
        self.post(self.CREDITED)
        self.assertEqual(self.post(self.BALANCE).json()['recorded'], 0)
        self.assertEqual(self.post(self.CREDITED).json()['recorded'], 0)
        # Money rows only: the fake balance (100) is not the payment (a reconciliation note is expected).
        self.assertEqual(LedgerEntry.objects.exclude(status=EntryStatus.DISAGREEMENT).count(), 1)

    def test_a_balance_notification_alone_reads_the_statement(self):
        self.assertEqual(self.post(self.BALANCE).json()['recorded'], 1)

    def test_a_forged_notification_is_refused_and_records_nothing(self):
        body = json.dumps(self.CREDITED).encode()
        response = self.client.post(
            reverse('payments:wise_webhook'), data=body, content_type='application/json',
            headers={'x-signature-sha256': base64.b64encode(b'forged').decode()},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_an_unreadable_incoming_transfer_asks_wise_to_retry(self):
        self.use({('GET', '/incoming-transfers/'): WiseApiError('down', 500)})
        self.assertEqual(self.post(self.CREDITED).status_code, 502)

    def test_an_unreadable_statement_is_logged_not_retried_forever(self):
        self.use({('GET', '/balances/5'): WiseApiError('SCA required', 403)})
        with self.assertLogs('marvin.wise', level='WARNING'):
            response = self.post(self.BALANCE)
        self.assertEqual(response.status_code, 200)


class WiseConvertTests(SimpleTestCase):
    def answers(self, movement=None, extra=None):
        movement = movement or {
            'id': 900, 'state': 'COMPLETED', 'sourceAmount': {'value': 100, 'currency': 'USD'},
            'targetAmount': {'value': 92.1, 'currency': 'EUR'}, 'rate': 0.9215,
            'feeAmounts': [{'value': 0.5, 'currency': 'USD'}],
        }
        return {
            ('GET', '/balances/1'): balance(1, 'USD'), ('GET', '/balances/2'): balance(2, 'EUR'),
            ('POST', '/quotes'): {'id': 'q-1'}, ('POST', '/balance-movements'): movement, **(extra or {}),
        }

    def test_converts_with_a_balance_quote_and_a_keyed_movement(self):
        client = FakeClient(self.answers())
        result = WiseFundsProvider(client).convert('1', '2', Decimal('100'), 'USD', 'EUR', idempotency_key='sweep-5')
        quote = next(c for c in client.calls if c[1].endswith('/quotes'))
        self.assertEqual(quote[2]['payOut'], 'BALANCE')
        movement = next(c for c in client.calls if c[1].endswith('/balance-movements'))
        self.assertEqual(movement[2], {'quoteId': 'q-1', 'sourceBalanceId': 1, 'targetBalanceId': 2})
        self.assertEqual(movement[3], {'X-idempotence-uuid': _idempotence_uuid('convert:sweep-5')})
        self.assertEqual((result.target_amount, result.rate, result.fee), (Decimal('92.1'), Decimal('0.9215'), Decimal('0.5')))

    def test_a_refused_quote_is_a_provider_error(self):
        client = FakeClient(self.answers(extra={('POST', '/quotes'): WiseApiError('forbidden', 403)}))
        with self.assertRaises(ProviderError):
            WiseFundsProvider(client).convert('1', '2', Decimal('1'), 'USD', 'EUR', idempotency_key='k')

    def test_a_conversion_that_is_not_completed_is_not_recorded(self):
        client = FakeClient(self.answers(movement={'id': 9, 'state': 'PENDING'}))
        with self.assertRaises(ProviderError):
            WiseFundsProvider(client).convert('1', '2', Decimal('1'), 'USD', 'EUR', idempotency_key='k')

    def test_refuses_an_invested_jar_and_a_missing_key(self):
        client = FakeClient(self.answers(extra={('GET', '/balances/2'): balance(2, 'EUR', state='INVESTED')}))
        with self.assertRaises(ProviderError):
            WiseFundsProvider(client).convert('1', '2', Decimal('1'), 'USD', 'EUR', idempotency_key='k')
        with self.assertRaises(ProviderError):
            WiseFundsProvider(FakeClient(self.answers())).convert('1', '2', Decimal('1'), 'USD', 'EUR', idempotency_key='')


class WiseListAccountsTests(SimpleTestCase):
    def test_main_balances_are_marked_standard_and_jars_are_not(self):
        client = FakeClient({('GET', '/balances'): [
            {'id': 1, 'currency': 'EUR', 'type': 'STANDARD', 'name': None,
             'amount': {'value': 10, 'currency': 'EUR'}, 'investmentState': 'NOT_INVESTED'},
            {'id': 2, 'currency': 'EUR', 'type': 'SAVINGS', 'name': 'DE-EUR:x',
             'amount': {'value': 0, 'currency': 'EUR'}, 'investmentState': 'NOT_INVESTED'},
        ]})
        accounts = WiseFundsProvider(client).list_accounts()
        self.assertEqual([(a.external_id, a.standard) for a in accounts], [('1', True), ('2', False)])
        self.assertIn('types=STANDARD,SAVINGS', client.calls[-1][1])

    def test_an_unexpected_reply_is_a_provider_error(self):
        with self.assertRaises(ProviderError):
            WiseFundsProvider(FakeClient({('GET', '/balances'): {'oops': 1}})).list_accounts()


@override_settings(WISE_WEBHOOK_PUBLIC_KEY=PUBLIC_PEM, USE_WISE=True, FUNDS_RECONCILE_SETTLE_SECONDS=0,
                   FUNDS_PROVIDERS=['payments.gateways.wise_funds.WiseFundsProvider'])
class WiseBalanceCheckTests(TestCase):
    """A balance notification makes Marvin compare that balance with its ledger."""

    def setUp(self):
        registry.reset()
        self.addCleanup(registry.reset)
        FundAccount.objects.create(label='Pool EUR 1', kind=AccountKind.POOL, currency='EUR',
                                   provider='wise', external_id='5')
        registry.register_provider(WiseFundsProvider(FakeClient({
            ('GET', '/balances/5'): balance(5, value='40.00'),
            ('GET', '/statement.json'): {'transactions': []},
        })))
        registry._loaded = True

    def test_a_balance_notification_flags_money_moved_outside_marvin(self):
        body = json.dumps({'event_type': 'balances#update', 'data': {'balance_id': 5}}).encode()
        with mock.patch('funds.alerts.alert') as alert:
            response = self.client.post(reverse('payments:wise_webhook'), data=body, content_type='application/json',
                                        headers={'x-signature-sha256': sign(body)})
        self.assertEqual(response.status_code, 200)
        entry = LedgerEntry.objects.get(status=EntryStatus.DISAGREEMENT)
        self.assertIn('ledger 0.00, provider 40.00', entry.description)
        self.assertTrue(alert.called)


class WiseBalanceChangeParseTests(SimpleTestCase):
    DATA = {
        'balance_id': 5, 'currency': 'EUR', 'amount': 50.5, 'transaction_type': 'debit',
        'occurred_at': '2026-12-18T14:02:00Z', 'post_transaction_balance_amount': 120.25,
        'channel_name': 'TRANSFER', 'transfer_reference': 'TR-77', 'step_id': 's-1',
        'resource': {'type': 'balance-account', 'id': 9, 'profile_id': 1},
    }

    def parse(self, **over):
        event = {'event_type': 'balances#update', 'data': {**self.DATA, **over}}
        return WiseFundsProvider.notification_actions(event, 'delivery-1')

    def test_the_payload_becomes_a_balance_change(self):
        actions = self.parse()
        self.assertEqual(actions['refresh'], ['5'])
        change = actions['changes'][0]
        self.assertEqual((change.external_id, change.direction, change.amount, change.currency),
                         ('5', 'out', Decimal('50.5'), 'EUR'))
        self.assertEqual((change.balance_after, change.channel, change.reference, change.step_id, change.delivery_id),
                         (Decimal('120.25'), 'TRANSFER', 'TR-77', 's-1', 'delivery-1'))
        self.assertEqual(WiseFundsProvider.notification_actions(
            {'event_type': 'balances#update', 'data': {**self.DATA, 'transaction_type': 'credit'}})['changes'][0].direction, 'in')

    def test_a_payload_missing_what_a_record_needs_gives_no_change_but_still_prompts_a_check(self):
        for over in ({'transaction_type': 'other'}, {'amount': 'x'}, {'amount': 0}, {'currency': ''},
                     {'occurred_at': 'soon'}):
            with self.subTest(over=over):
                actions = self.parse(**over)
                self.assertEqual((actions['changes'], actions['refresh']), ([], ['5']))
        self.assertIsNone(self.parse(post_transaction_balance_amount='n/a')['changes'][0].balance_after)

    def test_other_events_carry_no_changes(self):
        self.assertNotIn('changes', WiseFundsProvider.notification_actions(
            {'event_type': 'account-details-payment#state-change', 'data': {'target_account_id': '6'}}))


@override_settings(WISE_WEBHOOK_PUBLIC_KEY=PUBLIC_PEM, USE_WISE=True, FUNDS_RECONCILE_SETTLE_SECONDS=0,
                   FUNDS_PROVIDERS=['payments.gateways.wise_funds.WiseFundsProvider'])
class WiseAppMoveTests(TestCase):
    """What happens when the accountant moves money in Wise's own app."""

    def setUp(self):
        registry.reset()
        self.addCleanup(registry.reset)
        self.jar = FundAccount.objects.create(label='DE-EUR:gala', kind=AccountKind.EVENT, currency='EUR',
                                              provider='wise', external_id='5')
        registry.register_provider(WiseFundsProvider(FakeClient({
            ('GET', '/balances/5'): balance(5, value='0.00'), ('GET', '/statement.json'): {'transactions': []},
        })))
        registry._loaded = True

    def hook(self, **over):
        data = {'balance_id': 5, 'currency': 'EUR', 'amount': 30, 'transaction_type': 'credit',
                'occurred_at': timezone.now().isoformat(), 'post_transaction_balance_amount': 30,
                'channel_name': 'TRANSFER', 'transfer_reference': 'APP-1', 'step_id': 'a', **over}
        body = json.dumps({'event_type': 'balances#update', 'data': data}).encode()
        return self.client.post(reverse('payments:wise_webhook'), data=body, content_type='application/json',
                                headers={'x-signature-sha256': sign(body), 'X-Delivery-Id': over.get('delivery', 'd-1')})

    def test_a_move_in_the_app_alerts_and_is_listed_with_its_details(self):
        with mock.patch('funds.alerts.alert') as alert:
            self.assertEqual(self.hook().status_code, 200)
        event = BalanceEvent.objects.get()
        self.assertEqual((event.explained, event.delivery_id, event.reference), (False, 'd-1', 'APP-1'))
        self.assertEqual(alert.call_args_list[0].args[0], 'Money moved outside Marvin')

    def test_a_replayed_delivery_alerts_once(self):
        with mock.patch('funds.alerts.alert') as alert:
            self.hook()
            self.hook()
        self.assertEqual(BalanceEvent.objects.count(), 1)
        self.assertEqual([c.args[0] for c in alert.call_args_list].count('Money moved outside Marvin'), 1)
