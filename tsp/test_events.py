from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP
from tsp.models import Event, Expense, RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.tests import make_committee, make_event, make_requester, make_user


class EventRulesTests(TestCase):
    """Who may create events, and which events still take requests."""

    def setUp(self):
        self.owner = make_user('eventowner', [GROUP_REQUESTER])
        self.chair = make_user('eventchair', [GROUP_TSP])

    def test_only_the_committee_can_open_an_event(self):
        payload = {'name': 'Rogue', 'location': 'X', 'start_date': '2099-01-01',
                   'end_date': '2099-01-02', 'accepting_requests': 'on'}
        self.client.force_login(self.owner)
        self.client.post(reverse('event_create'), payload)
        self.assertFalse(Event.objects.get(name='Rogue').accepting_requests)
        self.assertContains(self.client.get(reverse('event_list')), 'Propose Event')

    def test_an_event_cannot_end_before_it_starts(self):
        self.client.force_login(self.chair)
        self.client.post(reverse('event_create'), {
            'name': 'Backwards', 'location': 'X', 'start_date': '2099-01-05',
            'end_date': '2099-01-01', 'accepting_requests': 'on'})
        self.assertFalse(Event.objects.filter(name='Backwards').exists())

    def test_closed_events_cannot_be_requested_for(self):
        closed = [
            Event.objects.create(name='Past', location='X',
                                 start_date=date(2020, 1, 1), end_date=date(2020, 1, 2)),
            Event.objects.create(name='Off', location='X', accepting_requests=False,
                                 start_date=date(2099, 1, 1), end_date=date(2099, 1, 2)),
            Event.objects.create(name='Lapsed', location='X', requests_open_until=date(2020, 1, 1),
                                 start_date=date(2099, 1, 1), end_date=date(2099, 1, 2)),
        ]
        self.client.force_login(self.owner)
        for event in closed:
            with self.subTest(event=event.name):
                self.client.post(reverse('request_create'), {
                    'event': event.pk, 'description': 'T',
                    'expenses-TOTAL_FORMS': '1', 'expenses-INITIAL_FORMS': '0',
                    'expenses-MIN_NUM_FORMS': '1', 'expenses-MAX_NUM_FORMS': '1000',
                    'expenses-0-category': 'flight', 'expenses-0-description': 'Flight',
                    'expenses-0-estimated_amount': '100', 'expenses-0-estimated_currency': 'EUR'})
                self.assertFalse(TravelRequest.objects.filter(event=event).exists())

    def test_open_for_requests_agrees_with_the_queryset(self):
        events = [
            Event.objects.create(name=f'E{i}', location='X', **kw)
            for i, kw in enumerate([
                dict(start_date=date(2099, 1, 1), end_date=date(2099, 1, 2)),
                dict(start_date=date(2020, 1, 1), end_date=date(2020, 1, 2)),
                dict(accepting_requests=False, start_date=date(2099, 1, 1), end_date=date(2099, 1, 2)),
                dict(requests_open_until=date(2020, 1, 1), start_date=date(2099, 1, 1), end_date=date(2099, 1, 2)),
                dict(requests_open_until=date(2099, 1, 1), start_date=date(2099, 2, 1), end_date=date(2099, 2, 2)),
            ])
        ]
        in_queryset = set(Event.open_for_requests().values_list('pk', flat=True))
        for event in events:
            self.assertEqual(event.pk in in_queryset, event.is_open_for_requests(), event.name)


class EventCategoryTests(TestCase):
    """An event can cover costs the policy leaves out, and requesters see exactly those."""

    def setUp(self):
        self.committee = make_user('categorycommittee', [GROUP_TSP])
        self.owner = make_requester('categoryowner')
        self.event = make_event()

    def save_event(self, **extra):
        self.client.force_login(self.committee)
        self.client.post(reverse('event_edit', args=[self.event.pk]), {
            'name': self.event.name, 'location': 'Prague', 'start_date': '2027-06-14',
            'end_date': '2027-06-16', 'approval_percent': '100', 'accepting_requests': 'on', **extra})
        self.event.refresh_from_db()

    def test_ticked_and_custom_categories_are_stored(self):
        self.save_event(offered_categories=['visa'], custom_categories='Childcare,  childcare , Flight,')
        self.assertEqual(self.event.extra_expense_categories, ['visa', 'Childcare'])
        self.assertIn(('visa', 'Visa fees'), self.event.expense_categories())

    def test_a_category_name_cannot_carry_markup(self):
        self.save_event(custom_categories='<script>')
        self.assertEqual(self.event.extra_expense_categories, [])

    def request_with(self, category):
        self.client.force_login(self.owner)
        self.client.post(reverse('request_create'), {
            'event': self.event.pk, 'description': 'Talk',
            'expenses-TOTAL_FORMS': '1', 'expenses-INITIAL_FORMS': '0',
            'expenses-0-category': category, 'expenses-0-description': 'Fee',
            'expenses-0-estimated_amount': '60', 'expenses-0-estimated_currency': 'EUR',
        })
        return Expense.objects.filter(request__user=self.owner, category=category).first()

    def test_requesters_can_claim_what_the_event_covers_and_nothing_else(self):
        self.assertIsNone(self.request_with('visa'))
        self.save_event(offered_categories=['visa'], custom_categories='Childcare')
        self.assertEqual(self.request_with('visa').get_category_display(), 'Visa fees')
        self.owner = make_requester('secondowner')  # one request per person and event
        self.assertEqual(self.request_with('Childcare').get_category_display(), 'Childcare')


class EventFilterTests(TestCase):
    def test_a_date_that_is_not_a_date_is_ignored(self):
        self.client.force_login(make_user('filterer', [GROUP_REQUESTER]))
        for value in ('abc', '2026-13-45'):
            with self.subTest(value=value):
                self.assertEqual(self.client.get(reverse('event_list'), {'from': value}).status_code, 200)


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
        # Opening it takes it off the queue.
        self.client.post(reverse('event_edit', args=[event.pk]), {
            'name': event.name, 'location': event.location, 'start_date': event.start_date,
            'end_date': event.end_date, 'approval_percent': '100', 'accepting_requests': 'on',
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


class ProposalEditTests(TestCase):
    def test_editing_a_proposal_keeps_it_waiting_and_opening_it_tells_the_proposer(self):
        from django.core import mail
        event = make_event()
        event.proposed_by, event.accepting_requests = make_requester('editproposer'), False
        event.proposed_by.email = 'editproposer@example.org'
        event.proposed_by.save()
        event.save()
        self.client.force_login(make_committee('editchair'))
        data = {'name': 'Renamed', 'location': event.location, 'start_date': event.start_date,
                'end_date': event.end_date, 'approval_percent': '100', 'budget_currency': 'EUR'}
        self.client.post(reverse('event_edit', args=[event.pk]), data)
        event.refresh_from_db()
        self.assertEqual((event.name, event.proposed_by_id is None, len(mail.outbox)), ('Renamed', False, 0))
        self.client.post(reverse('event_edit', args=[event.pk]), {**data, 'accepting_requests': 'on'})
        event.refresh_from_db()
        self.assertEqual((event.proposed_by, len(mail.outbox)), (None, 1))
