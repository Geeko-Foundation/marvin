"""Changes asked for in the 19 November 2026 walkthrough."""

from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import reverse

from payments.models import PaymentRecord
from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP
from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_event, make_requester, make_user


class FinanceCancelTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.finance = make_user('counter', [GROUP_FINANCE])
        self.client.force_login(self.finance)

    def cancel(self, travel_request):
        self.client.post(reverse('request_cancel', args=[travel_request.pk]))
        travel_request.refresh_from_db()
        return travel_request.state

    def test_finance_can_cancel_a_request_waiting_for_payment(self):
        travel_request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT)
        self.assertEqual(self.cancel(travel_request), RequestState.CANCELLED)

    def test_finance_cannot_cancel_before_it_reaches_them(self):
        travel_request = make_request(self.owner, RequestState.ACCEPTED)
        response = self.client.post(reverse('request_cancel', args=[travel_request.pk]))
        self.assertEqual(response.status_code, 403)

    def test_a_payment_under_way_stops_the_cancel(self):
        travel_request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT)
        PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(travel_request), object_id=travel_request.pk,
            gateway_id='wise-api', amount=Decimal('500'), currency='EUR', recipient_name='T',
            recipient_email='t@example.org', reference=travel_request.reference, status='processing',
        )
        self.assertEqual(self.cancel(travel_request), RequestState.SUBMITTED_FOR_PAYMENT)


class ReviewButtonTests(TestCase):

    def test_a_request_under_review_offers_reject_but_not_cancel(self):
        travel_request = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED)
        self.client.force_login(make_user('reviewer', [GROUP_TSP]))
        response = self.client.get(reverse('request_detail', args=[travel_request.pk]))
        self.assertContains(response, 'Reject Request')
        self.assertNotContains(response, 'Cancel Request')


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


class BulkApproveTests(TestCase):

    def test_approving_everything_selected_says_so(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        ids = [make_request(owner, RequestState.SUBMITTED).pk for _ in range(2)]
        self.client.force_login(make_user('reviewer', [GROUP_TSP]))
        response = self.client.post(
            reverse('request_batch_review'), {'request_ids': ids, 'action': 'approve'}, follow=True,
        )
        self.assertContains(response, 'All selected requests approved.')


class FinanceDashboardTests(TestCase):

    def test_recently_paid_links_to_the_request(self):
        travel_request = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.PAID)
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, reverse('request_detail', args=[travel_request.pk]))


class EventProposalTests(TestCase):

    def propose(self, user, **extra):
        self.client.force_login(user)
        return self.client.post(reverse('event_create'), {
            'name': 'Asia Summit', 'location': 'Tokyo', 'start_date': '2027-08-01',
            'end_date': '2027-08-03', **extra,
        })

    def test_a_requester_proposes_an_event_that_stays_closed(self):
        from tsp.models import Event
        self.propose(make_user('traveller', [GROUP_REQUESTER]), budget='99999', accepting_requests='on',
                     suggested_budget='5000', budget_currency='USD')
        event = Event.objects.get(name='Asia Summit')
        self.assertFalse(event.accepting_requests)
        self.assertIsNone(event.budget)
        self.assertEqual((event.suggested_budget, event.budget_currency), (Decimal('5000'), 'USD'))

    def test_finance_can_propose_too(self):
        response = self.propose(make_user('counter', [GROUP_FINANCE]))
        self.assertRedirects(response, reverse('event_list'), fetch_redirect_response=False)

    def test_the_committee_still_creates_an_open_event(self):
        from tsp.models import Event
        self.propose(make_user('reviewer', [GROUP_TSP]), accepting_requests='on', approval_percent='100',
                     budget_currency='EUR')
        self.assertTrue(Event.objects.get(name='Asia Summit').accepting_requests)


class OrganiserTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.organiser = make_user('organiser', [GROUP_REQUESTER])
        self.request = make_request(self.owner, RequestState.SUBMITTED)
        self.event = self.request.event
        self.event.organizers.add(self.organiser)
        self.client.force_login(self.organiser)

    def approve(self, travel_request, amount='500'):
        expense = travel_request.expenses.get()
        self.client.post(reverse('request_approve', args=[travel_request.pk]), {
            'expense_id': expense.pk, f'approved_amount_{expense.pk}': amount,
            f'approved_currency_{expense.pk}': 'EUR', 'approval_percent': '100',
        })
        travel_request.refresh_from_db()
        return travel_request.state

    def test_an_organiser_reviews_their_events_requests(self):
        response = self.client.get(reverse('request_detail', args=[self.request.pk]))
        self.assertContains(response, 'Organiser review')
        # Enter in an amount submits the form, so approving asks first (#88).
        self.assertContains(response, f'data-confirm="Approve {self.request.reference}?"')
        self.assertEqual(self.approve(self.request), RequestState.APPROVED)

    def test_an_organiser_cannot_touch_another_event(self):
        other = make_request(self.owner, RequestState.SUBMITTED)
        other.event.organizers.clear()
        self.assertEqual(self.client.get(reverse('request_detail', args=[other.pk])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('request_approve', args=[other.pk])).status_code, 403,
        )

    def test_an_organiser_stays_within_the_budget(self):
        self.event.budget, self.event.budget_currency = Decimal('100'), 'EUR'
        self.event.save()
        self.assertEqual(self.approve(self.request), RequestState.SUBMITTED)

    def test_the_role_ends_90_days_after_the_event(self):
        from datetime import date, timedelta
        self.event.start_date = self.event.end_date = date.today() - timedelta(days=91)
        self.event.save()
        self.assertEqual(self.client.get(reverse('request_detail', args=[self.request.pk])).status_code, 403)

    def test_an_organiser_edits_only_the_details_and_cannot_pay(self):
        page = self.client.get(reverse('event_edit', args=[self.event.pk]))
        self.assertTemplateUsed(page, 'tsp/events/organiser.html')
        self.assertEqual(self.client.get(reverse('payments:dashboard')).status_code, 403)

    def test_the_dashboard_lists_requests_to_review(self):
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, 'Events you organise')
        self.assertContains(response, self.request.reference)

    def test_the_committee_picks_organisers_on_the_event(self):
        self.client.force_login(make_user('chair', [GROUP_TSP]))
        event = self.event
        self.client.post(reverse('event_edit', args=[event.pk]), {
            'name': event.name, 'location': event.location, 'start_date': event.start_date,
            'end_date': event.end_date, 'approval_percent': '100', 'budget_currency': 'EUR',
            'accepting_requests': 'on', 'organizers': [self.owner.pk],
        })
        self.assertEqual(list(event.organizers.all()), [self.owner])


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
        self.assertContains(page, 'Print signed form')

    def test_the_signed_form_shows_actual_costs(self):
        travel_request = make_request(self.owner, RequestState.ACCEPTED, actual='480')
        page = self.client.get(reverse('request_form', args=[travel_request.pk]))
        self.assertContains(page, 'Actual Expenses')
        self.assertContains(page, '480.00 EUR')


class OrganiserMoreTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.organiser = make_user('organiser', [GROUP_REQUESTER])
        self.request = make_request(self.owner, RequestState.SUBMITTED)
        self.request.event.organizers.add(self.organiser)
        self.client.force_login(self.organiser)

    def test_an_organiser_rejects_with_a_reason(self):
        self.client.post(reverse('request_reject', args=[self.request.pk]), {'notes': 'Out of scope'})
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, RequestState.REJECTED)

    def test_an_organiser_writes_and_reads_internal_notes(self):
        from tsp.models import Comment
        self.client.post(reverse('request_comment', args=[self.request.pk]),
                         {'body': 'Strong talk, worth it', 'internal': 'on'})
        self.assertTrue(Comment.objects.get(body='Strong talk, worth it').internal)
        self.client.force_login(self.owner)
        page = self.client.get(reverse('request_detail', args=[self.request.pk]))
        self.assertNotContains(page, 'Strong talk, worth it')

    def test_an_organiser_downloads_their_events_documents(self):
        from django.core.files.base import ContentFile
        from tsp.models import Document
        doc = Document(request=self.request, kind='receipt', original_name='r.pdf',
                       mimetype='application/pdf', size=4, uploaded_by=self.owner)
        doc.file.save('r.pdf', ContentFile(b'%PDF'), save=True)
        response = self.client.get(reverse('document_download', args=[doc.pk]))
        self.assertEqual(response.status_code, 200)

    def test_an_organiser_does_not_see_drafts(self):
        draft = make_request(self.owner, RequestState.DRAFT)
        draft.event.organizers.add(self.organiser)
        self.assertEqual(self.client.get(reverse('request_detail', args=[draft.pk])).status_code, 403)

    def test_an_organiser_cannot_cancel(self):
        response = self.client.post(reverse('request_cancel', args=[self.request.pk]))
        self.assertEqual(response.status_code, 403)

    def test_bulk_review_only_touches_their_event(self):
        other = make_request(self.owner, RequestState.SUBMITTED)
        other.event.organizers.clear()
        self.client.post(reverse('request_batch_review'),
                         {'request_ids': [self.request.pk, other.pk], 'action': 'approve'})
        self.request.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.request.state, RequestState.APPROVED)
        self.assertEqual(other.state, RequestState.SUBMITTED)

    def test_someone_who_organises_nothing_cannot_bulk_review(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('request_batch_review'),
                                    {'request_ids': [self.request.pk], 'action': 'approve'})
        self.assertEqual(response.status_code, 403)

    def test_organisers_hear_about_new_requests_for_their_event(self):
        from unittest import mock
        draft = make_request(self.owner, RequestState.DRAFT)
        draft.event.organizers.add(self.organiser)
        with mock.patch('profile.services.push_notifications.send_push_to_user') as push:
            from tsp.services.state_machine import transition_request
            transition_request(draft, RequestState.SUBMITTED, self.owner)
        self.assertIn(self.organiser, [c.args[0] for c in push.call_args_list])


class RequestLinkTests(TestCase):

    def test_request_mentions_become_tsp_links(self):
        from tsp.templatetags.tsp_tags import link_requests
        from tsp.models import TravelRequest
        req = TravelRequest.objects.create(
            user=make_requester('linked'), event=make_event(), description='T')
        html = link_requests(f'request {req.pk} <b>')
        self.assertIn(f'href="{reverse("request_detail", args=[req.pk])}"', html)
        self.assertIn(f'>{req.reference}</a>', html)
        self.assertIn('&lt;b&gt;', html)
        self.assertIn(f'>{req.reference}</a>', link_requests(f'wise-api {req.reference}'))
        self.assertEqual(link_requests('wise-api TSR-009999'), 'wise-api TSR-009999')


class MultiUploadTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.request = make_request(self.owner, RequestState.ACCEPTED, actual='480')
        self.client.force_login(self.owner)

    def pdf(self, name):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(name, b'%PDF-1.4 test', content_type='application/pdf')

    def test_three_documents_go_up_together(self):
        self.client.post(reverse('request_document_upload', args=[self.request.pk]), {
            'kind': 'receipt', 'file': self.pdf('r.pdf'),
            'kind_1': 'invoice', 'file_1': self.pdf('i.pdf'),
            'kind_2': 'signed_form', 'file_2': self.pdf('s.pdf'),
        })
        self.assertEqual(self.request.missing_document_kinds(), [])

    def test_one_document_still_works(self):
        self.client.post(reverse('request_document_upload', args=[self.request.pk]),
                         {'kind': 'receipt', 'file': self.pdf('r.pdf')})
        self.assertEqual(self.request.documents.count(), 1)

    def test_one_bad_file_uploads_nothing(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.post(reverse('request_document_upload', args=[self.request.pk]), {
            'kind': 'receipt', 'file': self.pdf('r.pdf'),
            'kind_1': 'invoice', 'file_1': SimpleUploadedFile('x.exe', b'MZ'),
        })
        self.assertEqual(self.request.documents.count(), 0)


class EventMoneyTests(TestCase):

    def test_each_stage_shows_its_requests_and_money(self):
        from tsp.views import _event_money
        owner = make_user('traveller', [GROUP_REQUESTER])
        first = make_request(owner, RequestState.DRAFT, amount='100')
        event = first.event
        for state, amount in ((RequestState.SUBMITTED, '200'), (RequestState.APPROVED, '300'),
                              (RequestState.ACCEPTED, '50'), (RequestState.REJECTED, '999')):
            other = make_request(owner, state, amount=amount)
            other.event = event
            other.save()
        row = next(r for r in _event_money() if r['event'] == event)
        draft, requested, approved, paid = row['stages']
        self.assertEqual((draft['count'], draft['money']), (1, [('EUR', Decimal('100'))]))
        self.assertEqual((requested['count'], requested['money']), (1, [('EUR', Decimal('200'))]))
        self.assertEqual((approved['count'], approved['money']), (2, [('EUR', Decimal('350'))]))
        self.assertEqual(paid['count'], 0)

    def test_finance_sees_the_table(self):
        make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED)
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        self.assertContains(self.client.get(reverse('dashboard')), 'Money by event')


@override_settings(WISE_BALANCE_FETCH=True)
class WiseBalanceTests(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.delete('wise-balance')

    def test_finance_sees_the_wise_balance(self):
        from unittest import mock
        wise = mock.Mock()
        wise.list_balances.return_value = [
            {'amount': {'value': 0, 'currency': 'AUD'}},
            {'amount': {'value': 1500.5, 'currency': 'USD'}},
            {'amount': {'value': 926814.02, 'currency': 'EUR'}},
        ]
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        with mock.patch('payments.gateways.wise_api.get_wise_client', return_value=wise):
            response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.context['wise_balance'],
                         [('EUR', Decimal('926814.02'), 'EUR balance'), ('USD', Decimal('1500.5'), 'USD balance')])
        self.assertContains(response, 'Wise balance')
        self.assertContains(response, '€926,814.02')
        self.assertContains(response, '$1,500.50')

    def test_a_wise_outage_does_not_break_the_dashboard(self):
        from unittest import mock
        from payments.gateways.wise_api import WiseApiError
        wise = mock.Mock()
        wise.list_balances.side_effect = WiseApiError('down', 503)
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        with mock.patch('payments.gateways.wise_api.get_wise_client', return_value=wise):
            self.assertContains(self.client.get(reverse('dashboard')), 'Wise did not answer')


class BudgetByFinanceTests(TestCase):

    def setUp(self):
        self.event = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED).event

    def edit(self, user, data):
        self.client.force_login(user)
        return self.client.post(reverse('event_edit', args=[self.event.pk]), data)

    def test_the_committee_cannot_set_the_budget(self):
        e = self.event
        self.edit(make_user('chair', [GROUP_TSP]), {
            'name': 'Renamed', 'location': e.location, 'start_date': e.start_date, 'end_date': e.end_date,
            'approval_percent': '100', 'accepting_requests': 'on', 'budget': '99999', 'budget_currency': 'USD',
        })
        self.event.refresh_from_db()
        self.assertEqual(self.event.name, 'Renamed')
        self.assertIsNone(self.event.budget)

    def test_finance_sets_the_budget_and_nothing_else(self):
        self.edit(make_user('counter', [GROUP_FINANCE]),
                  {'budget': '8000', 'budget_currency': 'EUR', 'name': 'Renamed'})
        self.event.refresh_from_db()
        self.assertEqual(self.event.budget, Decimal('8000'))
        self.assertNotEqual(self.event.name, 'Renamed')

    def test_a_requester_cannot_edit_an_event(self):
        response = self.edit(make_user('someone', [GROUP_REQUESTER]), {'budget': '1'})
        self.assertEqual(response.status_code, 403)


class ShortfallTests(TestCase):

    def test_an_upcoming_budget_bigger_than_the_balance_is_flagged(self):
        from tsp.views import _event_money, _shortfalls
        event = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED).event
        event.budget, event.budget_currency = Decimal('10000'), 'EUR'
        event.save()
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('8000'))]),
                         [('EUR', Decimal('10000'), Decimal('8000'), Decimal('2000'))])
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('12000'))]), [])
        self.assertEqual(_shortfalls(_event_money(), None), [])
        # Two balances in one currency count together, not just the last one.
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('23529')), ('EUR', Decimal('1'))]), [])

    def test_an_event_without_a_budget_counts_what_is_asked_for(self):
        from tsp.views import _event_money, _shortfalls
        make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED, amount='900')
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('100'))])[0][3], Decimal('800'))


class OrganiserAdvanceTests(TestCase):

    def test_an_organiser_cannot_grant_an_advance(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        organiser = make_user('organiser', [GROUP_REQUESTER])
        travel_request = make_request(owner, RequestState.SUBMITTED)
        travel_request.event.organizers.add(organiser)
        self.client.force_login(organiser)
        expense = travel_request.expenses.get()
        self.client.post(reverse('request_approve', args=[travel_request.pk]), {
            'expense_id': expense.pk, f'approved_amount_{expense.pk}': '500',
            f'approved_currency_{expense.pk}': 'EUR', 'approval_percent': '100',
            'advance_amount': '400', 'advance_currency': 'EUR',
        })
        travel_request.refresh_from_db()
        self.assertEqual(travel_request.state, RequestState.APPROVED)
        self.assertIsNone(travel_request.advance_amount)


class ProposedQueueTests(TestCase):

    def test_a_proposal_waits_in_the_committee_queue_until_opened(self):
        from tsp.models import Event
        proposer = make_user('traveller', [GROUP_REQUESTER])
        self.client.force_login(proposer)
        self.client.post(reverse('event_create'), {
            'name': 'Asia Summit', 'location': 'Tokyo', 'start_date': '2099-08-01', 'end_date': '2099-08-03',
        })
        event = Event.objects.get(name='Asia Summit')
        self.assertEqual(event.proposed_by, proposer)
        self.client.force_login(make_user('chair', [GROUP_TSP]))
        self.assertIn(event, self.client.get(reverse('dashboard')).context['proposed_events'])
        # Saving it once reviewed takes it off the queue, whether or not it is opened yet.
        self.client.post(reverse('event_edit', args=[event.pk]), {
            'name': event.name, 'location': event.location, 'start_date': event.start_date,
            'end_date': event.end_date, 'approval_percent': '100',
        })
        self.assertNotIn(event, self.client.get(reverse('dashboard')).context['proposed_events'])

    def test_a_proposal_for_a_past_event_can_still_be_accepted(self):
        from datetime import date
        event = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED).event
        event.start_date, event.end_date = date(2020, 5, 1), date(2020, 5, 3)
        event.proposed_by, event.accepting_requests = make_user('proposer', [GROUP_REQUESTER]), False
        event.save()
        self.client.force_login(make_user('chair', [GROUP_TSP]))
        response = self.client.get(reverse('dashboard'))
        self.assertIn(event, response.context['proposed_events'])
        self.assertContains(response, reverse('event_accept', args=[event.pk]))


class NotificationSettingsTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.client.force_login(self.owner)

    def test_switching_a_kind_off_stops_its_email(self):
        from django.core import mail
        from tsp.services.state_machine import transition_request
        self.client.post(reverse('notification_settings'), {'notify': ['rejected', 'paid']})
        self.owner.profile.refresh_from_db()
        self.assertIn('approved', self.owner.profile.muted_notifications)
        travel_request = make_request(self.owner, RequestState.SUBMITTED)
        mail.outbox.clear()
        transition_request(travel_request, RequestState.APPROVED, make_user('chair', [GROUP_TSP]))
        self.assertFalse([m for m in mail.outbox if self.owner.email in m.to])

    def test_kinds_left_on_still_arrive(self):
        from django.core import mail
        from tsp.services.state_machine import transition_request
        travel_request = make_request(self.owner, RequestState.SUBMITTED)
        mail.outbox.clear()
        transition_request(travel_request, RequestState.APPROVED, make_user('chair', [GROUP_TSP]))
        self.assertTrue([m for m in mail.outbox if self.owner.email in m.to])

    def test_finance_and_organisers_hear_about_internal_notes(self):
        from unittest import mock
        from profile.services.push_notifications import notify_request_comment
        travel_request = make_request(self.owner, RequestState.SUBMITTED)
        organiser = make_user('organiser', [GROUP_REQUESTER])
        travel_request.event.organizers.add(organiser)
        finance = make_user('counter', [GROUP_FINANCE])
        chair = make_user('chair', [GROUP_TSP])
        with mock.patch('profile.services.push_notifications.send_push_to_user') as push:
            notify_request_comment(travel_request, chair, internal=True)
        told = {c.args[0] for c in push.call_args_list}
        self.assertEqual(told, {organiser, finance})


class NotificationChoicesTests(TestCase):

    def kinds_for(self, user):
        self.client.force_login(user)
        return [kind for kind, _, _ in self.client.get(reverse('profile')).context['notification_kinds']]

    def test_a_requester_is_not_offered_internal_notes(self):
        kinds = self.kinds_for(make_user('traveller', [GROUP_REQUESTER]))
        self.assertNotIn('internal_note', kinds)
        self.assertIn('approved', kinds)

    def test_finance_is_offered_what_finance_receives(self):
        kinds = self.kinds_for(make_user('counter', [GROUP_FINANCE]))
        self.assertEqual(set(kinds), {'submitted_for_payment', 'internal_note'})


class PayoutChangeTests(TestCase):

    def setUp(self):
        self.user = make_user('traveller', [GROUP_REQUESTER])
        self.user.set_password('right-password-1')
        self.user.save()
        self.profile = self.user.profile

    def form(self, **extra):
        from profile.forms import WiseRecipientForm
        data = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115', 
                'bank_iban': 'DE89370400440532013000', **extra}
        return WiseRecipientForm(data, profile=self.profile)

    def test_first_setup_needs_no_password(self):
        self.profile.wise_account_id = None
        self.assertTrue(self.form().is_valid())

    def test_changing_an_existing_account_needs_the_password(self):
        self.profile.wise_account_id = 111
        self.assertIn('current_password', self.form().errors)
        self.assertIn('current_password', self.form(current_password='wrong').errors)
        self.assertTrue(self.form(current_password='right-password-1').is_valid())

    def test_a_new_account_is_logged_and_emailed(self):
        from unittest import mock
        from django.core import mail
        from profile.models import AuditLogEntry
        from profile.services.wise_verification import run_verification_step
        self.profile.wise_account_id = 111
        self.profile.save()
        state = {'account_id': 222, 'banking': {'banking_method': 'iban', 'bank_iban': 'DE89370400440532013000'}}
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=mock.Mock()):
            run_verification_step(self.profile, state, 'finalize')
        entry = AuditLogEntry.objects.get(action='profile.payout_account_changed')
        self.assertIn('111 -> 222', entry.detail)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])

    def test_wrong_passwords_use_up_the_days_attempts(self):
        from django.core.cache import caches
        caches['limits'].clear()
        self.profile.wise_account_id = 111
        self.profile.save()
        self.client.force_login(self.user)
        data = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115', 
                'bank_iban': 'DE89370400440532013000', 'recreate': '1'}
        for attempt in range(5):
            self.client.post(reverse('signup_banking'), {**data, 'current_password': f'guess-{attempt}'})
        response = self.client.post(reverse('signup_banking'), {**data, 'current_password': 'right-password-1'})
        self.assertContains(response, 'Too many attempts')

    def test_an_account_wise_dropped_still_needs_the_password_to_replace(self):
        self.profile.wise_account_id = 111
        self.profile.banking_method = 'iban'
        self.profile.save()
        from profile.services.wise_recipient import clear_stale_wise_recipient
        clear_stale_wise_recipient(self.profile)
        self.assertIsNone(self.profile.wise_account_id)
        self.assertIn('current_password', self.form().errors)

    def test_replacing_a_dropped_account_is_logged_and_emailed(self):
        from unittest import mock
        from django.core import mail
        from profile.models import AuditLogEntry
        from profile.services.wise_verification import run_verification_step
        self.profile.wise_account_id = None
        self.profile.banking_method = 'iban'
        self.profile.save()
        state = {'account_id': 222, 'banking': {'banking_method': 'iban', 'bank_iban': 'DE89370400440532013000'}}
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=mock.Mock()):
            run_verification_step(self.profile, state, 'finalize')
        entry = AuditLogEntry.objects.get(action='profile.payout_account_changed')
        self.assertIn('(cleared) -> 222', entry.detail)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])


class CancelWhilePayingTests(TestCase):

    def test_an_advance_still_being_paid_blocks_the_cancel(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        travel_request = make_request(owner, RequestState.ACCEPTED)
        PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(travel_request), object_id=travel_request.pk,
            gateway_id='wise-csv', amount=Decimal('100'), currency='EUR', recipient_name='T',
            recipient_email='t@example.org', reference=travel_request.reference,
            status='exported', purpose='advance',
        )
        self.client.force_login(owner)
        self.client.post(reverse('request_cancel', args=[travel_request.pk]))
        travel_request.refresh_from_db()
        self.assertEqual(travel_request.state, RequestState.ACCEPTED)


class DocumentAccessTests(TestCase):
    """Who may open an upload, and that it opens in the browser."""

    def setUp(self):
        from django.core.files.base import ContentFile

        from tsp.models import Document
        self.owner = make_requester('docowner')
        self.request = make_request(self.owner, RequestState.ACCEPTED)
        self.doc = Document(request=self.request, kind='receipt', original_name='r.pdf',
                            mimetype='text/html', size=4, uploaded_by=self.owner)
        self.doc.file.save('r.pdf', ContentFile(b'%PDF'), save=True)
        self.url = reverse('document_download', args=[self.doc.pk])

    def get(self, user, **params):
        self.client.force_login(user)
        return self.client.get(self.url, params)

    def test_the_owner_views_it_in_the_browser(self):
        response = self.get(self.owner)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')  # not the uploader's claim
        self.assertTrue(response['Content-Disposition'].startswith('inline'))
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')

    def test_download_saves_it_instead(self):
        response = self.get(self.owner, download=1)
        self.assertTrue(response['Content-Disposition'].startswith('attachment'))

    def test_another_requester_cannot_open_it(self):
        self.assertEqual(self.get(make_requester('stranger')).status_code, 403)

    def test_a_tsp_member_who_does_not_organise_the_event_cannot_open_it(self):
        self.assertEqual(self.get(make_user('notorganiser', [GROUP_TSP])).status_code, 403)

    def test_a_tsp_member_who_organises_the_event_can(self):
        member = make_user('organisingmember', [GROUP_TSP])
        self.request.event.organizers.add(member)
        self.request.state = RequestState.SUBMITTED
        self.request.save()
        self.assertEqual(self.get(member).status_code, 200)

    def test_finance_can_open_it_to_check_a_payment(self):
        self.assertEqual(self.get(make_user('docfinance', [GROUP_FINANCE])).status_code, 200)

    def test_the_viewer_may_frame_the_document_but_only_from_our_own_pages(self):
        self.assertEqual(self.get(self.owner)['X-Frame-Options'], 'SAMEORIGIN')

    def test_the_page_offers_the_in_page_viewer_only_to_those_who_can_open_it(self):
        page_url = reverse('request_detail', args=[self.request.pk])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(page_url), 'data-doc-view="pdf"')
        self.client.force_login(make_user('curious', [GROUP_TSP]))
        page = self.client.get(page_url)
        self.assertContains(page, 'r.pdf')
        self.assertNotContains(page, 'data-doc-view')

    def test_viewer_kind_follows_the_extension(self):
        from tsp.models import Document
        for name, kind in (('a.PDF', 'pdf'), ('a.jpeg', 'image'), ('a.png', 'image'), ('a.exe', '')):
            self.assertEqual(Document(original_name=name).viewer_kind, kind)
