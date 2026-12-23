from django.test import TestCase
from django.urls import reverse

from profile.decorators import get_profile
from profile.groups import GROUP_FINANCE
from tsp.models import RequestState, TravelRequest
from tsp.services.request_access import COMMITTEE, FINANCE, ORGANISER, OWN, sees_others, visible_requests
from tsp.tests import make_committee, make_event, make_requester, make_user


class VisibleRequestsTests(TestCase):
    def setUp(self):
        self.event = make_event()
        self.mine = make_requester('mine')
        self.other = make_requester('other')
        self.my_request = TravelRequest.objects.create(
            user=self.mine, event=self.event, description='x', state=RequestState.SUBMITTED)
        self.their_request = TravelRequest.objects.create(
            user=self.other, event=self.event, description='y', state=RequestState.SUBMITTED)
        self.their_draft = TravelRequest.objects.create(
            user=self.other, event=self.event, description='z', state=RequestState.DRAFT)

    def reasons(self, user):
        return {r.pk: r.reason for r in visible_requests(user, get_profile(user))}

    def test_a_requester_sees_only_their_own(self):
        self.assertEqual(self.reasons(self.mine), {self.my_request.pk: OWN})
        self.assertFalse(sees_others(self.mine, get_profile(self.mine)))

    def test_the_committee_sees_everything_and_own_wins(self):
        member = make_committee('member')
        own = TravelRequest.objects.create(user=member, event=self.event, description='m')
        reasons = self.reasons(member)
        self.assertEqual(len(reasons), 4)
        self.assertEqual(reasons[own.pk], OWN)
        self.assertEqual(reasons[self.their_draft.pk], COMMITTEE)

    def test_finance_sees_everything(self):
        self.assertEqual(set(self.reasons(make_user('fin', [GROUP_FINANCE])).values()), {FINANCE})

    def test_an_organiser_sees_their_events_submitted_requests_not_drafts(self):
        organiser = make_requester('organiser')
        self.event.organizers.add(organiser)
        self.assertEqual(self.reasons(organiser), {self.my_request.pk: ORGANISER, self.their_request.pk: ORGANISER})
        self.assertTrue(sees_others(organiser, get_profile(organiser)))

    def test_organising_another_event_shows_nothing_of_this_one(self):
        organiser = make_requester('organiser')
        make_event().organizers.add(organiser)
        self.assertEqual(self.reasons(organiser), {})


class RequestListPageTests(VisibleRequestsTests):
    def page(self, user, query=''):
        self.client.force_login(user)
        return self.client.get(reverse('request_list') + query)

    def test_an_organiser_gets_two_lists_and_a_reason_badge(self):
        organiser = make_requester('organiser')
        self.event.organizers.add(organiser)
        page = self.page(organiser)
        self.assertContains(page, '<h2 class="font-semibold">My requests</h2>')
        self.assertContains(page, '>Organiser</span>')
        self.assertContains(page, f'>{self.their_request.reference}<')
        self.assertNotContains(page, f'>{self.their_draft.reference}<')

    def test_a_requester_gets_one_list_without_reason_column(self):
        page = self.page(self.mine)
        self.assertNotContains(page, 'Your role')
        self.assertNotContains(page, f'>{self.their_request.reference}<')

    def test_the_others_list_sorts_by_reason(self):
        self.assertEqual(self.page(make_committee('chair'), '?others-sort=reason').status_code, 200)

    def test_only_a_superuser_gets_the_admin_link(self):
        admin_url = reverse('admin:index')
        self.assertNotContains(self.page(make_committee('chair')), f'href="{admin_url}"')
        boss = make_requester('boss')
        boss.is_superuser = True
        boss.save()
        self.assertContains(self.page(boss), f'href="{admin_url}"')


class AlertsToastTests(VisibleRequestsTests):
    def test_a_requester_without_alerts_is_offered_a_toast_not_a_banner(self):
        self.client.force_login(self.mine)
        page = self.client.get(reverse('dashboard'))
        self.assertContains(page, 'data-alerts-prompt')
        self.assertContains(page, 'stack.appendChild(prompt)')   # moved into the toast stack
        self.assertContains(page, 'data-autohide="10000"')       # gone after 10 seconds
        self.assertNotContains(page, 'alert mb-6')               # the old full-width banner
