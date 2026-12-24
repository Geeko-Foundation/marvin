
from django.test import TestCase
from django.urls import reverse

from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_requester


class ActualCostsPageTests(TestCase):
    def test_each_box_has_a_label(self):
        owner = make_requester('costsowner')
        travel_request = make_request(owner, RequestState.ACCEPTED)
        self.client.force_login(owner)
        page = self.client.get(reverse('request_actuals', args=[travel_request.pk]))
        self.assertContains(page, 'for="id_expenses-0-actual_amount"')
        self.assertContains(page, 'for="id_expenses-0-actual_currency"')
