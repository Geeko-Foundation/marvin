from django.test import TestCase
from django.urls import reverse

from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_requester


class PageHelpTests(TestCase):
    """The requester's pages explain their rules in a "How this works" box."""

    def test_each_requester_page_shows_its_help(self):
        self.assertContains(self.client.get(reverse('signup')), 'Each email address can have only one account')
        owner = make_requester('helpowner')
        self.client.force_login(owner)
        approved = make_request(owner, RequestState.APPROVED)
        accepted = make_request(owner, RequestState.ACCEPTED)
        for url, text in (
            (reverse('request_create'), 'Organisers can ask for support for their own event'),
            (reverse('request_detail', args=[approved.pk]), 'Submitted for payment'),
            (reverse('request_accept_page', args=[approved.pk]), 'The approved amount can be lower'),
            (reverse('request_actuals', args=[accepted.pk]), 'lower of the approved and the actual amount'),
        ):
            response = self.client.get(url)
            self.assertContains(response, 'How this works', msg_prefix=url)
            self.assertContains(response, text, msg_prefix=url)
