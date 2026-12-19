from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from payments.gateways.wise_api import WiseApiError
from payments.gateways.wise_webhooks import EVENTS, Subscriptions, check_url

URL = 'https://marvin.example.org/payments/webhooks/wise/'


class FakeClient:
    sandbox = True
    mode_label = 'sandbox'

    def __init__(self, existing=(), refuse=None):
        self.existing, self.refuse, self.calls = list(existing), refuse, []

    def resolve_profile_id(self):
        return '77'

    def _request(self, method, path, payload=None, **kw):
        self.calls.append((method, path, payload))
        if self.refuse and method == self.refuse[0]:
            raise WiseApiError('no permission', 403)
        if method == 'GET':
            return self.existing
        return {'id': 'sub-%d' % len(self.calls)} if method == 'POST' else {}


class CheckUrlTests(SimpleTestCase):
    def test_a_public_https_domain_passes(self):
        self.assertEqual(check_url(URL), URL)

    def test_what_wise_refuses_is_refused_here_first(self):
        for bad in ('http://marvin.example.org/x', 'https://127.0.0.1/x', 'https://localhost/x',
                    'https://marvin.example.org:8443/x', 'https://marvin.example.org/x?a=1',
                    'https://u:p@marvin.example.org/x', '', 'https://intranet/x'):
            with self.subTest(bad), self.assertRaises(ValueError):
                check_url(bad)


@override_settings(WISE_WEBHOOK_PUBLIC_KEY='k')
class CommandTests(SimpleTestCase):
    def run_cmd(self, client, *args):
        out = StringIO()
        with mock.patch('payments.management.commands.wise_subscribe.get_wise_client', return_value=client):
            call_command('wise_subscribe', *args, stdout=out)
        return out.getvalue()

    def test_the_default_changes_nothing(self):
        client = FakeClient()
        out = self.run_cmd(client, '--url', URL)
        self.assertEqual([c[0] for c in client.calls], ['GET'])
        self.assertEqual(out.count('would create'), 4)

    def test_apply_creates_one_subscription_per_event_with_the_url_and_version(self):
        client = FakeClient()
        self.run_cmd(client, '--url', URL, '--apply')
        posts = [c for c in client.calls if c[0] == 'POST']
        self.assertEqual([p[2]['trigger_on'] for p in posts], list(EVENTS))
        self.assertTrue(all(p[1] == '/2026Q4/profiles/77/subscriptions' for p in posts))
        self.assertEqual(posts[0][2]['delivery'], {'version': '4.0.0', 'url': URL})

    def test_repeating_skips_what_exists_and_creates_only_what_is_missing(self):
        have = [{'id': 'a', 'trigger_on': EVENTS[0], 'delivery': {'url': URL}},
                {'id': 'b', 'trigger_on': EVENTS[1], 'delivery': {'url': 'https://other.example.org/x'}}]
        client = FakeClient(have)
        out = self.run_cmd(client, '--url', URL, '--apply')
        made = [c[2]['trigger_on'] for c in client.calls if c[0] == 'POST']
        self.assertEqual(made, list(EVENTS[1:]))
        self.assertIn('exists   ' + EVENTS[0], out)

    def test_an_unusable_address_stops_before_anything_is_sent(self):
        client = FakeClient()
        with self.assertRaisesMessage(CommandError, 'public domain'):
            self.run_cmd(client, '--url', 'https://127.0.0.1/x', '--apply')
        self.assertEqual(client.calls, [])

    def test_a_refusal_is_reported_and_stops_the_run(self):
        client = FakeClient(refuse=('POST',))
        with self.assertRaisesMessage(CommandError, 'Developer Hub'):
            self.run_cmd(client, '--url', URL, '--apply')
        self.assertEqual(len([c for c in client.calls if c[0] == 'POST']), 1)

    def test_delete_needs_apply_and_list_only_reads(self):
        client = FakeClient([{'id': 'a', 'trigger_on': EVENTS[0], 'name': 'x', 'delivery': {'url': URL}}])
        with self.assertRaises(CommandError):
            self.run_cmd(client, '--delete', 'a')
        self.assertIn('not made by Marvin', self.run_cmd(client, '--list'))
        self.run_cmd(client, '--delete', 'a', '--apply')
        self.assertEqual(client.calls[-1][:2], ('DELETE', '/2026Q4/profiles/77/subscriptions/a'))
