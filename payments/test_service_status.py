from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from payments.gateways.wise import WiseApiGateway


def reply(indicator, description):
    response = mock.Mock()
    response.json.return_value = {'status': {'indicator': indicator, 'description': description}}
    return response


@mock.patch('payments.gateways.wise.requests.get')
class WiseServiceStatusTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_each_indicator_is_passed_through(self, get):
        for indicator in ('none', 'minor', 'major', 'critical'):
            cache.clear()
            get.return_value = reply(indicator, 'Words')
            self.assertEqual(WiseApiGateway().service_status()['indicator'], indicator)

    def test_it_is_asked_once_and_then_remembered(self, get):
        get.return_value = reply('none', 'All Systems Operational')
        WiseApiGateway().service_status()
        WiseApiGateway().service_status()
        self.assertEqual(get.call_count, 1)

    def test_no_answer_or_a_strange_one_reads_as_unavailable(self, get):
        for effect in (requests.Timeout(), ValueError(), [reply('odd', 'x')], [mock.Mock(**{'json.return_value': []})]):
            cache.clear()
            get.side_effect = effect
            self.assertEqual(WiseApiGateway().service_status()['indicator'], 'unknown')


@override_settings(TWO_FACTOR_ENFORCED=True)
class ServiceStatusViewTests(TestCase):
    def test_anyone_gets_the_fragment_and_the_footer_asks_for_it(self):
        status = {'provider': 'Bank', 'indicator': 'minor', 'description': 'Slow <b>'}
        gateway = mock.Mock(**{'service_status.return_value': status})
        with mock.patch('payments.views.get_all_gateways', return_value=[gateway]):
            response = self.client.get(reverse('payments:service_status'))
        self.assertContains(response, 'Bank: Slow &lt;b&gt;')
        self.assertContains(response, 'bg-warning')
        url = reverse('payments:service_status')
        self.assertContains(self.client.get(reverse('password_reset')), url)
        self.assertNotContains(self.client.get(reverse('login')), url)
