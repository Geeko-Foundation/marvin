from django.test import TestCase, skipUnlessDBFeature
from django.urls import reverse

from tsp.models import RequestState, TravelRequest
from tsp.tests import make_event, make_requester


class OneRequestPerEventTests(TestCase):
    def setUp(self):
        self.event = make_event()
        self.user = make_requester('traveller')
        self.client.force_login(self.user)

    def existing(self, state=RequestState.SUBMITTED, user=None, event=None):
        return TravelRequest.objects.create(
            user=user or self.user, event=event or self.event, description='x', state=state)

    def data(self, event):
        return {
            'event': event.pk, 'description': 'Speaking',
            'expenses-TOTAL_FORMS': 1, 'expenses-INITIAL_FORMS': 0,
            'expenses-MIN_NUM_FORMS': 1, 'expenses-MAX_NUM_FORMS': 1000,
            'expenses-0-category': 'train', 'expenses-0-description': 'Train',
            'expenses-0-estimated_amount': '50', 'expenses-0-estimated_currency': 'EUR',
        }

    def apply(self):
        return self.client.post(reverse('request_create'), self.data(self.event))

    def test_a_second_request_for_the_event_is_refused_and_names_the_first(self):
        for state in (RequestState.DRAFT, RequestState.SUBMITTED, RequestState.APPROVED, RequestState.PAID):
            with self.subTest(state=state):
                first = self.existing(state)
                self.assertContains(self.apply(), f'You already have a request for this event: {first.reference}')
                self.assertEqual(TravelRequest.objects.count(), 1)
                first.delete()

    def test_a_rejected_or_cancelled_request_does_not_block_a_new_one(self):
        self.existing(RequestState.REJECTED)
        self.existing(RequestState.CANCELLED)
        self.assertEqual(self.apply().status_code, 302)
        self.assertEqual(TravelRequest.objects.count(), 3)

    def test_someone_elses_request_does_not_block_mine(self):
        self.existing(user=make_requester('other'))
        self.assertEqual(self.apply().status_code, 302)

    def test_a_request_cannot_be_moved_to_an_event_already_applied_for(self):
        self.existing()
        moving = self.existing(RequestState.DRAFT, event=make_event())
        page = self.client.post(reverse('request_edit', args=[moving.pk]), self.data(self.event))
        self.assertContains(page, 'You already have a request for this event')
        moving.refresh_from_db()
        self.assertNotEqual(moving.event_id, self.event.pk)

    def test_duplicates_made_before_the_rule_can_still_be_edited(self):
        self.existing()
        duplicate = self.existing(RequestState.DRAFT)
        page = self.client.post(reverse('request_edit', args=[duplicate.pk]), self.data(self.event))
        self.assertEqual(page.status_code, 302)
        duplicate.refresh_from_db()
        self.assertEqual(duplicate.description, 'Speaking')

    def test_the_event_card_offers_to_apply_only_once(self):
        link = f"{reverse('request_create')}?event={self.event.pk}"
        self.assertContains(self.client.get(reverse('event_list')), link)
        self.existing()
        self.assertNotContains(self.client.get(reverse('event_list')), link)

    def test_the_form_knows_which_events_are_taken_before_it_is_filled_in(self):
        self.existing(RequestState.CANCELLED)
        self.existing(user=make_requester('other'))
        self.assertEqual(self.client.get(reverse('request_create')).context['applied'], {})
        first = self.existing()
        taken = {str(self.event.pk): {'reference': first.reference, 'url': reverse('request_detail', args=[first.pk])}}
        self.assertEqual(self.client.get(reverse('request_create')).context['applied'], taken)
        # Its own event is not a clash while editing it, but another request sees it as taken.
        self.assertEqual(self.client.get(reverse('request_edit', args=[first.pk])).context['applied'], {})
        other = self.existing(RequestState.DRAFT, event=make_event())
        self.assertEqual(self.client.get(reverse('request_edit', args=[other.pk])).context['applied'], taken)

    @skipUnlessDBFeature('has_select_for_update')
    def test_applying_locks_the_person_so_a_double_click_makes_one_request(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as queries:
            self.apply()
        self.assertTrue(any('FOR UPDATE' in q['sql'] and 'auth_user' in q['sql'] for q in queries))
