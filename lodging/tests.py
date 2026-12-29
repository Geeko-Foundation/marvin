import datetime
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from tsp.tests import make_committee


@override_settings(ANYAPI_API_KEY='test-key')
@mock.patch('lodging.services.requests.post')
class HotelSearchTests(TestCase):
    def setUp(self):
        staff = make_committee('staff')
        staff.is_staff = True
        staff.save()
        self.client.force_login(staff)
        today = datetime.date.today()
        self.data = {'city': 'Nuremberg', 'check_in': today + datetime.timedelta(30),
                     'check_out': today + datetime.timedelta(32), 'adults': 1}

    def post(self):
        return self.client.post(reverse('lodging_search'), self.data)

    def test_results_are_listed_and_the_key_is_sent(self, post):
        hotel = {'name': 'Hotel A', 'image': 'https://img.example/a.jpg', 'url': 'javascript:alert(1)', 'price': 105.1958, 'pricePerNight': None, 'currency': 'EUR'}
        post.return_value.json.return_value = {'output': {'found': True, 'data': {'items': [hotel]}}}
        response = self.post()
        self.assertContains(response, 'Hotel A')
        self.assertContains(response, '105.20 EUR for the stay')
        self.assertContains(response, 'src="https://img.example/a.jpg"')
        self.assertNotContains(response, 'javascript:alert')
        self.assertEqual(post.call_args.kwargs['headers'], {'Authorization': 'Bearer test-key'})

    def test_links_carry_the_stay(self, post):
        hotel = {'name': 'Hotel A', 'url': 'https://www.booking.com/hotel/de/a.html'}
        post.return_value.json.return_value = {'output': {'found': True, 'data': {'items': [hotel]}}}
        self.assertContains(self.post(), (
            f'a.html?checkin={self.data["check_in"]}&amp;checkout={self.data["check_out"]}'
            '&amp;group_adults=1&amp;no_rooms=1&amp;selected_currency=EUR'))

    def test_a_failed_request_is_reported(self, post):
        post.side_effect = requests.Timeout
        self.assertContains(self.post(), 'The hotel search failed')

    def test_bad_dates_cost_nothing(self, post):
        self.data['check_out'] = self.data['check_in']
        self.assertContains(self.post(), 'after check-in')
        post.assert_not_called()

    def test_only_staff_can_search(self, post):
        self.client.force_login(User.objects.create_user('someone', password='x'))
        self.assertEqual(self.post().status_code, 302)
        post.assert_not_called()
