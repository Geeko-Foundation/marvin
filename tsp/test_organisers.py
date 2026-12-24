from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from profile.groups import GROUP_REQUESTER, GROUP_TSP
from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_user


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
