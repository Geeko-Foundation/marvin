"""When a request's printable form can be opened from its page."""

from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_FINANCE, GROUP_REQUESTER
from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_user


class PrintFormTests(TestCase):

    def test_the_button_is_greyed_out_until_approved(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        finance = make_user('counter', [GROUP_FINANCE])
        approved = {
            RequestState.APPROVED, RequestState.ACCEPTED,
            RequestState.SUBMITTED_FOR_PAYMENT, RequestState.PAID,
        }
        for state in RequestState.values:
            travel_request = make_request(owner, state)
            form = reverse('request_form', args=[travel_request.pk])
            for user in (owner, finance):
                with self.subTest(state=state, user=user.username):
                    self.client.force_login(user)
                    response = self.client.get(reverse('request_detail', args=[travel_request.pk]))
                    if user == finance and response.status_code == 403:
                        self.assertEqual(state, RequestState.DRAFT)
                        continue
                    page = response.content.decode()
                    # Once accepted, the owner signs the agreement in the Reimbursement card instead.
                    linked = state in approved and not (user == owner and state == RequestState.ACCEPTED)
                    self.assertEqual(f'href="{form}"' in page, linked)
                    self.assertEqual('disabled aria-describedby="print-form-note"' in page, state not in approved)
