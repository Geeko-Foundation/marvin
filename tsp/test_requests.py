from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP
from tsp.models import DocumentKind, RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.test_request_payments import paid_request
from tsp.tests import make_event, make_requester, make_user


class RequestNumberTests(TestCase):
    """References are TYPE-NNNNNN, numbered from a counter, not from the primary key."""

    def make(self):
        return TravelRequest.objects.create(
            user=self.owner, event=self.event, description='T')

    def setUp(self):
        self.owner = make_requester('numbered')
        self.event = make_event()

    def test_first_reference_starts_at_the_configured_number(self):
        req = self.make()
        self.assertEqual((req.request_type, req.number), ('TSR', 1000))
        self.assertEqual(req.reference, 'TSR-001000')
        self.assertEqual(self.make().reference, 'TSR-001001')

    def test_number_is_independent_of_the_primary_key(self):
        req = self.make()
        TravelRequest.objects.filter(pk=req.pk).delete()
        again = self.make()
        self.assertNotEqual(again.number, req.number)  # never reused

    def test_number_does_not_change_when_saved_again(self):
        req = self.make()
        req.description = 'changed'
        req.save()
        req.refresh_from_db()
        self.assertEqual(req.number, 1000)

    def test_search_finds_a_request_by_reference(self):
        from profile.groups import GROUP_TSP
        req = self.make()
        self.client.force_login(make_user('searcher', [GROUP_TSP]))
        for query in (req.reference, 'tsr1000', '1000'):
            response = self.client.get(reverse('search'), {'q': query})
            self.assertRedirects(response, reverse('request_detail', args=[req.pk]))


class RequestLinkTests(TestCase):

    def test_request_mentions_become_tsp_links(self):
        from tsp.models import TravelRequest
        from tsp.templatetags.tsp_tags import link_requests
        req = TravelRequest.objects.create(
            user=make_requester('linked'), event=make_event(), description='T')
        html = link_requests(f'request {req.pk} <b>')
        self.assertIn(f'href="{reverse("request_detail", args=[req.pk])}"', html)
        self.assertIn(f'>{req.reference}</a>', html)
        self.assertIn('&lt;b&gt;', html)
        self.assertIn(f'>{req.reference}</a>', link_requests(f'wise-api {req.reference}'))
        self.assertEqual(link_requests('wise-api TSR-009999'), 'wise-api TSR-009999')


class NewRequestAccessTests(TestCase):

    def test_a_visitor_is_sent_to_sign_in(self):
        response = self.client.get(reverse('request_create'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response['Location'])

    def test_finance_alone_cannot_create_a_request(self):
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        self.assertEqual(self.client.get(reverse('request_create')).status_code, 403)


class HistoryVisibilityTests(TestCase):
    """Requesters see what happened and which team did it; staff see who."""

    def setUp(self):
        from tsp.models import StateHistory
        self.owner = make_user('historyowner', [GROUP_REQUESTER])
        self.finance = make_user('historyfinance', [GROUP_FINANCE])
        self.finance.first_name, self.finance.last_name = 'Fiona', 'Ledger'
        self.finance.save()
        self.req = TravelRequest.objects.create(
            user=self.owner, event=make_event(), state=RequestState.PAID, description='T')
        StateHistory.objects.create(
            request=self.req, user=self.finance, from_state='approved', to_state='accepted',
            notes='Fine [over budget by 40 EUR]')
        StateHistory.objects.create(
            request=self.req, user=self.finance, from_state='submitted_for_payment',
            to_state='paid', notes='Payment via Wise Batch CSV')

    def page(self, user):
        self.client.force_login(user)
        return self.client.get(reverse('request_detail', args=[self.req.pk])).content.decode()

    def test_the_requester_sees_the_team_not_the_username_or_internal_notes(self):
        html = self.page(self.owner)
        self.assertNotIn('Fiona Ledger', html)
        self.assertIn('Finance', html)
        self.assertNotIn('Travel committee', html)
        self.assertNotIn('over budget', html)
        self.assertIn('Paid via Wise', html)
        self.assertNotIn('Wise Batch CSV', html)

    def test_staff_still_see_who_did_it(self):
        html = self.page(make_user('historytsp', [GROUP_TSP]))
        self.assertIn('Fiona Ledger', html)
        self.assertIn('over budget by 40 EUR', html)


class TransitionMessageTests(TestCase):
    def test_a_refused_change_names_the_states_in_words(self):
        from tsp.services.state_machine import StateTransitionError, transition_request

        req = paid_request(make_user('wordsowner', [GROUP_REQUESTER]))
        with self.assertRaises(StateTransitionError) as raised:
            transition_request(req, RequestState.CANCELLED, req.user)
        self.assertEqual(str(raised.exception), f'{req.reference} cannot go from Paid to Cancelled.')


class RequestActionsPlacementTests(TestCase):
    """The request's actions follow its details, so they are read before acting."""

    def test_actions_come_after_the_expenses_and_documents(self):
        owner = make_user('placementowner', [GROUP_REQUESTER])
        req = paid_request(owner, RequestState.DRAFT)
        self.client.force_login(owner)
        html = self.client.get(reverse('request_detail', args=[req.pk])).content.decode()
        self.assertLess(html.index('>Documents</h2>'), html.index('>Submit for Review<'))
        self.assertLess(html.index('>Submit for Review<'), html.index('>Comments</h2>'))


class RequestProgressTests(TestCase):
    """The request page shows how far a request has got and what it is waiting on."""

    def page_for(self, state, history=()):
        finance = make_user('progressfinance', [GROUP_FINANCE])
        req = paid_request(make_user('progressowner', [GROUP_REQUESTER]), state=state)
        for to_state in history:
            req.state_history.create(to_state=to_state, from_state=None, user=finance)
        self.client.force_login(finance)
        return self.client.get(reverse('request_detail', args=[req.pk]))

    def test_an_approved_request_waits_for_the_requester(self):
        page = self.page_for(RequestState.APPROVED)
        self.assertContains(page, '2 of 5 stages')
        self.assertContains(page, 'aria-current="step"', count=1)
        self.assertContains(page, 'Waiting for the requester to accept')

    def test_an_accepted_request_names_what_is_missing(self):
        page = self.page_for(RequestState.ACCEPTED)
        self.assertContains(page, '3 of 5 stages')
        self.assertContains(page, 'after the trip: Actual costs, Receipt, Invoice, Signed Form.')

    def test_a_rejected_request_stops_where_it_got_to(self):
        page = self.page_for(RequestState.REJECTED, history=[RequestState.SUBMITTED, RequestState.REJECTED])
        self.assertContains(page, 'Not approved')
        self.assertContains(page, '1 of 5 stages')
        self.assertContains(page, 'Status:')


class ReimbursementFlowTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.client.force_login(self.owner)

    def test_accepting_goes_home_with_a_friendly_message(self):
        travel_request = make_request(self.owner, RequestState.APPROVED)
        from tsp.forms import AcceptForm
        response = self.client.post(reverse('request_accept', args=[travel_request.pk]),
                                    {name: 'on' for name in AcceptForm.base_fields}, follow=True)
        travel_request.refresh_from_db()
        self.assertEqual(travel_request.state, RequestState.ACCEPTED)
        self.assertRedirects(response, reverse('dashboard'))
        self.assertContains(response, 'Enjoy the event')

    def test_documents_come_after_the_actual_costs(self):
        travel_request = make_request(self.owner, RequestState.ACCEPTED)
        page = self.client.get(reverse('request_detail', args=[travel_request.pk]))
        self.assertContains(page, 'Update costs')
        self.assertContains(page, 'once your actual costs are in')
        expense = travel_request.expenses.get()
        expense.actual_amount, expense.actual_currency = Decimal('480'), 'EUR'
        expense.save()
        page = self.client.get(reverse('request_detail', args=[travel_request.pk]))
        self.assertContains(page, 'id="upload-documents"')
        self.assertNotContains(page, 'Review and sign agreement')

    def test_signing_is_the_last_step_below_the_uploads(self):
        travel_request = make_request(self.owner, RequestState.ACCEPTED, actual='480')
        url = reverse('request_detail', args=[travel_request.pk])
        travel_request.documents.create(kind=DocumentKind.RECEIPT, original_name='r.pdf', size=1, uploaded_by=self.owner)
        page = self.client.get(url)
        self.assertContains(page, 'once your receipt and invoice are uploaded')
        self.assertNotContains(page, 'Review and sign agreement')
        travel_request.documents.create(kind=DocumentKind.INVOICE, original_name='i.pdf', size=1, uploaded_by=self.owner)
        html = self.client.get(url).content.decode()
        self.assertGreater(html.index('Review and sign agreement'), html.index('id="upload-documents"'))
        self.assertIn('after the trip: Signed Form.', html)
        travel_request.documents.create(kind=DocumentKind.SIGNED_FORM, original_name='s.pdf', size=1, uploaded_by=self.owner)
        page = self.client.get(url)
        self.assertNotContains(page, 'Review and sign agreement')
        self.assertContains(page, '4 of 5 stages')
        self.assertContains(page, 'once the event starts.')
        TravelRequest.objects.filter(pk=travel_request.pk).update(early_claim_allowed=True)
        self.assertContains(self.client.get(url), 'Waiting for the requester to submit it for payment')

    def test_the_signed_form_shows_actual_costs(self):
        travel_request = make_request(self.owner, RequestState.ACCEPTED, actual='480')
        page = self.client.get(reverse('request_form', args=[travel_request.pk]))
        self.assertContains(page, 'Actual Expenses')
        self.assertContains(page, '480.00 EUR')
