from unittest import mock

from django.test import TestCase

from payments.gateways.wise_api import API_PATH, WiseApiClient


class WisePathTests(TestCase):
    """Every call goes under the versioned prefix, apart from the two Wise has no versioned form of."""

    def test_calls_use_the_versioned_prefix(self):
        wise = WiseApiClient(api_token='t', profile_id='1', sandbox=True)
        as_list = [lambda: wise.list_balances(), lambda: wise.get_rate('EUR', 'USD')]
        calls = [
            lambda: wise.get_payee(5),
            lambda: wise.create_quote(source_currency='EUR', target_currency='USD', target_amount=1),
            lambda: wise.create_transfer(quote_id='q', target_account=5, reference='r'),
            lambda: wise.create_batch_group('b', 'EUR'),
            lambda: wise.add_batch_transfer('g', quote_id='q', target_account=5, reference='r',
                                            customer_transaction_id='c'),
            lambda: wise.complete_batch_group('g'),
            lambda: wise.fund_transfer(7),
            lambda: wise.simulate_sandbox_transfer_step(7, 'processing'),
            lambda: wise.get_transfer(7),
            lambda: wise.reverse_transfer(7),
            lambda: wise.get_currencies(),
        ]
        with mock.patch.object(wise._session, 'request') as request:
            for payload, group in (([{'id': 1, 'rate': 1, 'type': 'STANDARD'}], as_list),
                                   ({'id': 1, 'version': 1}, calls)):
                request.return_value = mock.Mock(status_code=200, headers={}, **{'json.return_value': payload})
                for call in group:
                    call()
        paths = [c.args[1].removeprefix(wise.base_url) for c in request.call_args_list]
        self.assertEqual(len(paths), 14)  # complete_batch_group makes two calls
        for path in paths:
            self.assertTrue(path.startswith(API_PATH + '/'), path)
