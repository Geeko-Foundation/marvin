"""When a request's printable form is offered."""

from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_FINANCE, GROUP_REQUESTER
from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_user


class PrintFormTests(TestCase):

    def test_the_form_is_offered_only_once_approved(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        finance = make_user('counter', [GROUP_FINANCE])
        offered = {
            RequestState.APPROVED, RequestState.ACCEPTED,
            RequestState.SUBMITTED_FOR_PAYMENT, RequestState.PAID,
        }
        for state in RequestState.values:
            travel_request = make_request(owner, state)
            url = reverse('request_detail', args=[travel_request.pk])
            for user in (owner, finance):
                # Once accepted, the owner is sent through the Reimbursement card instead.
                shown = state in offered and not (user == owner and state == RequestState.ACCEPTED)
                with self.subTest(state=state, user=user.username):
                    self.client.force_login(user)
                    response = self.client.get(url)
                    if user == finance and response.status_code == 403:
                        self.assertEqual(state, RequestState.DRAFT)
                        continue
                    self.assertEqual('Print Form' in response.content.decode(), shown)

    def test_no_empty_actions_card(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        self.client.force_login(owner)
        for state, shown in ((RequestState.SUBMITTED, True), (RequestState.REJECTED, False),
                             (RequestState.CANCELLED, False)):
            with self.subTest(state=state):
                page = self.client.get(reverse('request_detail', args=[make_request(owner, state).pk]))
                self.assertEqual('>Actions</h2>' in page.content.decode(), shown)
