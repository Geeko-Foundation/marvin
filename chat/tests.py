from datetime import timedelta
from decimal import Decimal

from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.core import mail
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from chat import services
from chat.models import LodgingInquiry, LodgingStatus, LodgingVote, Message, Room
from chat.routing import websocket_urlpatterns
from tsp.models import RequestState, TravelRequest
from tsp.tests import make_committee, make_event, make_requester, make_user

OFFER = {
    'nightly_rate_min': '95', 'nightly_rate_max': '110', 'currency': 'eur', 'rooms_offered': '9',
    'terms': 'Free cancellation until 7 days before', 'group_code': 'OSC27',
}


def offer_data(**extra):
    hold = (timezone.now() + timedelta(days=3)).strftime('%Y-%m-%dT%H:%M')
    return {**OFFER, 'hold_until': hold, **extra}


class LodgingBase(TestCase):
    def setUp(self):
        self.event = make_event()
        self.organiser = make_user('organiser', [])
        self.organiser.first_name = 'Olga'
        self.organiser.save()
        self.event.organizers.add(self.organiser)
        self.committee = make_committee('committee')
        self.traveller = make_requester('traveller')
        self.other = make_requester('other')
        for user in (self.traveller, self.other):
            TravelRequest.objects.create(user=user, event=self.event, description='Talk', state=RequestState.APPROVED)
        # Not going: still a draft.
        self.drafter = make_requester('drafter')
        TravelRequest.objects.create(user=self.drafter, event=self.event, description='x', state=RequestState.DRAFT)
        self.hotel = LodgingInquiry.objects.create(
            event=self.event, hotel_name='Hotel Centre', contact_email='desk@hotel.example',
            hotel_url='https://hotel.example', asked_check_in=self.event.start_date,
            asked_check_out=self.event.end_date, asked_guests=2,
            asked_rate=Decimal('80'), meets_policy=True, created_by=self.organiser,
        )
        mail.outbox = []

    def sent_hotel(self):
        services.send_inquiry(self.hotel, self.organiser)
        self.hotel.refresh_from_db()
        return self.hotel


class EmailTests(LodgingBase):
    def test_email_is_text_and_html_with_the_same_links(self):
        self.sent_hotel()
        message = mail.outbox[0]
        self.assertEqual(message.to, ['desk@hotel.example'])
        self.assertEqual(message.reply_to, [self.organiser.email])
        html = next(body for body, kind in message.alternatives if kind == 'text/html')
        for url in services.response_urls(self.hotel).values():
            self.assertIn(url, message.body)
            self.assertIn(url, html)

    def test_email_states_that_marvin_does_not_book_and_names_no_traveller(self):
        self.sent_hotel()
        message = mail.outbox[0]
        html = message.alternatives[0][0]
        for text in (message.body, html):
            self.assertIn('72 hours', text)
            self.assertIn('do not make bookings', text)
            self.assertNotIn(self.traveller.username, text)
            self.assertNotIn(self.traveller.email, text)

    def test_sending_starts_the_clock(self):
        hotel = self.sent_hotel()
        self.assertEqual(hotel.status, LodgingStatus.SENT)
        self.assertIsNotNone(hotel.sent_at)
        self.assertTrue(hotel.token_is_live)

    def test_a_failed_send_leaves_the_hotel_a_draft(self):
        with override_settings(MAILERS={'default': {'BACKEND': 'chat.tests.BrokenBackend'}}):
            with self.assertRaises(Exception):
                services.send_inquiry(self.hotel, self.organiser)
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.DRAFT)


from django.core.mail.backends.base import BaseEmailBackend  # noqa: E402


class BrokenBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        raise OSError('mail server down')


class HotelPageTests(LodgingBase):
    def setUp(self):
        super().setUp()
        self.sent_hotel()
        self.url = reverse('lodging_respond', args=[self.hotel.token])

    def test_an_unknown_token_is_a_404(self):
        self.assertEqual(self.client.get(reverse('lodging_respond', args=['nope'])).status_code, 404)

    def test_a_draft_has_no_page(self):
        draft = LodgingInquiry.objects.create(
            event=self.event, hotel_name='Draft', contact_email='a@b.example',
            asked_check_in=self.event.start_date, asked_check_out=self.event.end_date, asked_guests=1)
        self.assertEqual(self.client.get(reverse('lodging_respond', args=[draft.token])).status_code, 404)

    def test_the_page_needs_no_login_and_is_not_cached_or_indexed(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'no-store')
        # Never 'no-referrer': browsers then post with "Origin: null" and CSRF refuses the form.
        self.assertEqual(response['Referrer-Policy'], 'same-origin')

    def test_an_offer_is_recorded(self):
        response = self.client.post(self.url, offer_data())
        self.assertEqual(response.status_code, 200)
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.HELD)
        self.assertEqual(self.hotel.nightly_rate_min, Decimal('95'))
        self.assertEqual(self.hotel.currency, 'EUR')
        self.assertIsNone(self.hotel.entered_by)

    def test_changes_are_recorded_as_countered(self):
        self.client.post(self.url, offer_data(changes='1'))
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.COUNTERED)

    def test_a_hold_in_the_past_is_refused(self):
        past = (timezone.now() - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M')
        self.client.post(self.url, offer_data(hold_until=past))
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.SENT)

    def test_a_top_rate_below_the_lower_one_is_refused(self):
        self.client.post(self.url, offer_data(nightly_rate_max='50'))
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.SENT)

    def test_opening_the_decline_link_does_not_decline(self):
        # Mail scanners open links, so a GET must change nothing.
        self.client.get(reverse('lodging_decline', args=[self.hotel.token]))
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.SENT)

    def test_declining_needs_a_post(self):
        self.client.post(reverse('lodging_decline', args=[self.hotel.token]), {'reason': 'Full'})
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.DECLINED)
        self.assertEqual(self.hotel.decline_reason, 'Full')

    def test_an_expired_link_cannot_change_the_answer(self):
        self.hotel.token_expires_at = timezone.now() - timedelta(minutes=1)
        self.hotel.save()
        response = self.client.post(self.url, offer_data())
        self.assertTemplateUsed(response, 'chat/hotel_closed.html')
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.SENT)

    def test_a_closed_inquiry_cannot_be_answered(self):
        self.hotel.closed_at = timezone.now()
        self.hotel.save()
        self.assertTemplateUsed(self.client.get(self.url), 'chat/hotel_closed.html')

    def test_the_answer_can_be_changed_until_the_hold_ends(self):
        self.client.post(self.url, offer_data())
        self.client.post(self.url, offer_data(nightly_rate_min='90', nightly_rate_max=''))
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.nightly_rate_min, Decimal('90'))

    def test_an_answer_is_audited(self):
        from profile.audit_log import AuditLogEntry
        self.client.post(self.url, offer_data())
        self.assertTrue(AuditLogEntry.objects.filter(action='lodging.answered', target='Hotel Centre').exists())

    def test_too_many_requests_are_refused(self):
        from chat import views
        from django.core.cache import caches
        caches['limits'].clear()
        with self.settings():
            old = views.RESPONSE_LIMIT
            views.RESPONSE_LIMIT = 3
            try:
                codes = [self.client.get(self.url).status_code for _ in range(5)]
            finally:
                views.RESPONSE_LIMIT = old
        self.assertEqual(codes, [200, 200, 200, 404, 404])


class OrganiserTests(LodgingBase):
    def page(self):
        return reverse('lodging_accommodation', args=[self.event.pk])

    def test_a_requester_cannot_manage_accommodation(self):
        self.client.force_login(self.traveller)
        self.assertEqual(self.client.get(self.page()).status_code, 403)

    def test_an_anonymous_visitor_is_sent_to_sign_in(self):
        self.assertEqual(self.client.get(self.page()).status_code, 302)

    def test_the_organiser_and_the_committee_can(self):
        for user in (self.organiser, self.committee):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.page()).status_code, 200)

    def test_another_events_organiser_cannot(self):
        stranger = make_user('stranger', [])
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(self.page()).status_code, 403)

    def test_adding_a_hotel_sends_nothing(self):
        self.client.force_login(self.organiser)
        response = self.client.post(self.page(), {
            'hotel_name': 'Ibis', 'hotel_url': 'https://ibis.example', 'contact_email': 'desk@ibis.example',
            'asked_check_in': '2027-06-13', 'asked_check_out': '2027-06-17', 'asked_guests': '2',
            'asked_currency': 'EUR', 'asked_rate': '85',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.event.lodging_inquiries.get(hotel_name='Ibis').status, LodgingStatus.DRAFT)
        self.assertEqual(mail.outbox, [])

    def test_checkout_must_follow_checkin(self):
        self.client.force_login(self.organiser)
        self.client.post(self.page(), {
            'hotel_name': 'Ibis', 'contact_email': 'desk@ibis.example', 'asked_check_in': '2027-06-17',
            'asked_check_out': '2027-06-13', 'asked_guests': '2', 'asked_currency': 'EUR'})
        self.assertFalse(self.event.lodging_inquiries.filter(hotel_name='Ibis').exists())

    def test_sending_emails_the_hotel(self):
        self.client.force_login(self.organiser)
        self.client.post(reverse('lodging_send', args=[self.event.pk, self.hotel.pk]))
        self.assertEqual(len(mail.outbox), 1)
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.SENT)

    def test_a_hotel_of_another_event_cannot_be_reached_through_this_one(self):
        other_event = make_event()
        other_event.organizers.add(self.organiser)
        self.client.force_login(self.organiser)
        response = self.client.post(reverse('lodging_send', args=[other_event.pk, self.hotel.pk]))
        self.assertEqual(response.status_code, 404)

    def test_typing_in_a_reply_records_who_did_it(self):
        self.sent_hotel()
        self.client.force_login(self.organiser)
        self.client.post(reverse('lodging_answer', args=[self.event.pk, self.hotel.pk]), offer_data())
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.HELD)
        self.assertEqual(self.hotel.entered_by, self.organiser)

    def test_removing_a_draft_deletes_it_and_an_asked_hotel_is_kept(self):
        self.client.force_login(self.organiser)
        self.client.post(reverse('lodging_remove', args=[self.event.pk, self.hotel.pk]))
        self.assertFalse(LodgingInquiry.objects.filter(pk=self.hotel.pk).exists())

        asked = LodgingInquiry.objects.create(
            event=self.event, hotel_name='Asked', contact_email='a@b.example', status=LodgingStatus.SENT,
            asked_check_in=self.event.start_date, asked_check_out=self.event.end_date, asked_guests=1)
        self.client.post(reverse('lodging_remove', args=[self.event.pk, asked.pk]))
        asked.refresh_from_db()
        self.assertIsNotNone(asked.closed_at)

    def test_suggested_range_comes_from_offers(self):
        self.assertIsNone(services.suggested_range(self.event))
        self.sent_hotel()
        services.record_offer(self.hotel, {
            'nightly_rate_min': Decimal('95'), 'nightly_rate_max': Decimal('110'), 'currency': 'EUR',
            'rooms_offered': 5, 'hold_until': timezone.now() + timedelta(days=3)})
        self.assertEqual(services.suggested_range(self.event), (Decimal('95'), Decimal('110'), 'EUR'))


class RoomTests(LodgingBase):
    def test_opening_adds_travellers_and_organisers_but_not_drafters(self):
        room = services.open_room(self.event, self.organiser)
        members = set(room.members.all())
        self.assertEqual(members, {self.traveller, self.other, self.organiser})
        self.assertTrue(room.messages.filter(is_system=True).exists())
        self.assertIn("We've picked some hotels near the event", room.messages.get(is_system=True).body)

    def test_opening_again_reuses_the_room_and_respects_opt_out(self):
        room = services.open_room(self.event, self.organiser)
        room.opted_out.add(self.other)
        room.members.remove(self.other)
        late = make_requester('late')
        TravelRequest.objects.create(user=late, event=self.event, description='x', state=RequestState.ACCEPTED)
        again = services.open_room(self.event, self.organiser)
        self.assertEqual(again.pk, room.pk)
        self.assertIn(late, again.members.all())
        self.assertNotIn(self.other, again.members.all())
        self.assertEqual(Room.objects.count(), 1)

    def test_only_members_see_the_room(self):
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        self.assertEqual(self.client.get(reverse('chat-room', args=[room.pk])).status_code, 200)
        self.client.force_login(self.drafter)
        self.assertEqual(self.client.get(reverse('chat-room', args=[room.pk])).status_code, 404)

    def test_anonymous_visitors_are_sent_to_sign_in(self):
        room = services.open_room(self.event, self.organiser)
        response = self.client.get(reverse('chat-room', args=[room.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response['Location'])

    def test_the_room_lists_offers_and_the_do_not_book_notice(self):
        self.sent_hotel()
        services.record_offer(self.hotel, {
            'nightly_rate_min': Decimal('95'), 'currency': 'EUR', 'rooms_offered': 5,
            'hold_until': timezone.now() + timedelta(days=3), 'booking_url': 'https://hotel.example/book'})
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        page = self.client.get(reverse('chat-room', args=[room.pk])).content.decode()
        self.assertIn('Hotel Centre', page)
        self.assertIn('Marvin does not book', page)
        self.assertIn('https://hotel.example/book', page)

    def test_an_answer_is_announced_in_an_open_room(self):
        self.sent_hotel()
        room = services.open_room(self.event, self.organiser)
        services.record_offer(self.hotel, {
            'nightly_rate_min': Decimal('95'), 'currency': 'EUR', 'rooms_offered': 5,
            'hold_until': timezone.now() + timedelta(days=3)})
        self.assertTrue(room.messages.filter(is_system=True, body__contains='Hotel Centre replied').exists())

    def test_voting_replaces_the_earlier_pick(self):
        self.sent_hotel()
        services.record_offer(self.hotel, {
            'nightly_rate_min': Decimal('95'), 'currency': 'EUR', 'rooms_offered': 5,
            'hold_until': timezone.now() + timedelta(days=3)})
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        url = reverse('chat-vote', args=[room.pk])
        self.client.post(url, {'choice': str(self.hotel.pk)})
        self.client.post(url, {'choice': 'elsewhere'})
        vote = LodgingVote.objects.get(room=room, user=self.traveller)
        self.assertIsNone(vote.inquiry)
        self.assertEqual(LodgingVote.objects.count(), 1)

    def test_a_vote_for_a_hotel_with_no_offer_is_refused(self):
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        response = self.client.post(reverse('chat-vote', args=[room.pk]), {'choice': str(self.hotel.pk)})
        self.assertEqual(response.status_code, 404)

    def test_leaving_is_remembered_and_rejoining_works(self):
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        self.client.post(reverse('chat-leave', args=[room.pk]))
        self.assertNotIn(self.traveller, room.members.all())
        services.open_room(self.event, self.organiser)
        self.assertNotIn(self.traveller, room.members.all())
        self.client.post(reverse('chat-join', args=[self.event.pk]))
        self.assertIn(self.traveller, room.members.all())

    def test_someone_not_going_cannot_join(self):
        services.open_room(self.event, self.organiser)
        self.client.force_login(self.drafter)
        self.assertEqual(self.client.post(reverse('chat-join', args=[self.event.pk])).status_code, 403)

    def test_the_request_page_shows_the_card_only_to_the_traveller(self):
        services.open_room(self.event, self.organiser)
        request = TravelRequest.objects.get(user=self.traveller)
        self.client.force_login(self.traveller)
        page = self.client.get(reverse('request_detail', args=[request.pk])).content.decode()
        self.assertIn('Where will you stay?', page)
        self.client.force_login(self.committee)
        page = self.client.get(reverse('request_detail', args=[request.pk])).content.decode()
        self.assertNotIn('Where will you stay?', page)

    def test_the_nav_entry_appears_only_for_people_in_a_room(self):
        services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        self.assertContains(self.client.get(reverse('dashboard')), 'Stay &amp; chat')
        self.client.force_login(self.drafter)
        self.assertNotContains(self.client.get(reverse('dashboard')), 'Stay &amp; chat')


class HousekeepingTests(LodgingBase):
    def test_a_quiet_hotel_is_reminded_once_then_given_up_on(self):
        hotel = self.sent_hotel()
        mail.outbox = []
        start = hotel.sent_at
        services.run_housekeeping(start + timedelta(hours=10))
        self.assertEqual(mail.outbox, [])

        done = services.run_housekeeping(start + timedelta(hours=49))
        self.assertEqual(done['reminded'], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(mail.outbox[0].subject.startswith('Reminder'))

        services.run_housekeeping(start + timedelta(hours=60))
        self.assertEqual(len(mail.outbox), 1)  # never chased twice

        done = services.run_housekeeping(start + timedelta(hours=99))
        self.assertEqual(done['no_reply'], 1)
        hotel.refresh_from_db()
        self.assertEqual(hotel.status, LodgingStatus.NO_REPLY)

    def test_warnings_go_to_the_room_once_and_the_hold_then_expires(self):
        self.sent_hotel()
        room = services.open_room(self.event, self.organiser)
        hold = timezone.now() + timedelta(hours=30)
        services.record_offer(self.hotel, {
            'nightly_rate_min': Decimal('95'), 'currency': 'EUR', 'rooms_offered': 5, 'hold_until': hold})

        services.run_housekeeping(hold - timedelta(hours=23))
        services.run_housekeeping(hold - timedelta(hours=22))
        warnings = room.messages.filter(level='warning')
        self.assertEqual(warnings.count(), 1)

        services.run_housekeeping(hold - timedelta(hours=5))
        self.assertEqual(room.messages.filter(level='warning').count(), 2)

        services.run_housekeeping(hold + timedelta(minutes=1))
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.status, LodgingStatus.EXPIRED)
        self.assertTrue(room.messages.filter(body__contains='has expired').exists())

    def test_an_expired_hold_closes_the_hotels_page(self):
        self.sent_hotel()
        services.record_offer(self.hotel, {
            'nightly_rate_min': Decimal('95'), 'currency': 'EUR', 'rooms_offered': 5,
            'hold_until': timezone.now() + timedelta(hours=1)})
        services.run_housekeeping(timezone.now() + timedelta(hours=2))
        response = self.client.get(reverse('lodging_respond', args=[self.hotel.token]))
        self.assertTemplateUsed(response, 'chat/hotel_closed.html')


class RoomRetentionTests(LodgingBase):
    """The privacy policy promises a room is deleted after the event, once claims have closed and payments are done."""

    def setUp(self):
        super().setUp()
        self.room = services.open_room(self.event, self.organiser)
        services.post_system_message(self.room, 'Welcome')
        last_day = self.event.reimbursement_deadline()
        self.last_day = timezone.now().replace(year=last_day.year, month=last_day.month, day=last_day.day)
        self.after = self.last_day + timedelta(days=1)

    def test_a_room_stays_as_long_as_people_can_still_claim(self):
        LodgingVote.objects.create(room=self.room, user=self.traveller, inquiry=self.hotel)
        services.run_housekeeping(self.last_day)
        self.assertTrue(self.room.messages.exists())
        self.assertEqual((self.room.members.count(), self.room.votes.count()), (3, 1))

    def test_a_finished_room_goes_and_only_the_number_of_picks_is_kept(self):
        self.room.opted_out.add(self.drafter)
        closed = Room.objects.create(name='An earlier room', event=self.event, created_by=self.organiser, closed_at=timezone.now())
        for room, user, hotel in ((self.room, self.traveller, self.hotel), (self.room, self.other, self.hotel),
                                  (self.room, self.organiser, None), (closed, self.traveller, self.hotel)):
            LodgingVote.objects.create(room=room, user=user, inquiry=hotel)
        done = services.run_housekeeping(self.after)
        self.assertEqual(done['rooms_deleted'], 2)
        for model in (Room, Message, LodgingVote, Room.members.through, Room.opted_out.through):
            self.assertFalse(model.objects.exists(), model)
        self.hotel.refresh_from_db()
        self.assertEqual((self.hotel.picks, self.hotel.event), (3, self.event))
        # Another run finds nothing and does not count anything twice.
        self.assertEqual(services.run_housekeeping(self.after)['rooms_deleted'], 0)
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.picks, 3)

    def test_messages_stay_while_a_payment_is_still_due(self):
        TravelRequest.objects.filter(user=self.traveller).update(state=RequestState.SUBMITTED_FOR_PAYMENT)
        services.run_housekeeping(self.after)
        self.assertTrue(self.room.messages.exists())
        TravelRequest.objects.filter(user=self.traveller).update(state=RequestState.PAID)
        services.run_housekeeping(self.after)
        self.assertFalse(self.room.messages.exists())

    def test_another_events_payment_does_not_hold_these_messages(self):
        other_event = make_event()
        TravelRequest.objects.create(
            user=self.other, event=other_event, description='x', state=RequestState.SUBMITTED_FOR_PAYMENT)
        services.run_housekeeping(self.after)
        self.assertFalse(self.room.messages.exists())


class PopularHotelTests(LodgingBase):
    """What travellers picked before is offered to the organiser of the next event in the same city."""

    def setUp(self):
        super().setUp()
        self.next = self.event_in('Nuremberg, Germany', years=1)
        self.url = reverse('lodging_accommodation', args=[self.next.pk])

    def event_in(self, location, years):
        event = make_event()
        event.name, event.location = f'Year {years}', location
        event.start_date, event.end_date = (d.replace(year=d.year + years) for d in (event.start_date, event.end_date))
        event.save()
        event.organizers.add(self.organiser)
        return event

    def picked(self, event, name, picks, **extra):
        return LodgingInquiry.objects.create(event=event, hotel_name=name, contact_email='new@hotel.example', picks=picks, **extra)

    def names(self, event):
        return [(p['hotel'].hotel_name, p['picks']) for p in services.popular_hotels(event)]

    def test_picks_of_earlier_events_in_the_same_city_are_added_up(self):
        room = services.open_room(self.event, self.organiser)
        LodgingVote.objects.create(room=room, user=self.traveller, inquiry=self.hotel)   # its room is still there
        before = self.event_in(' nuremberg', years=-1)
        self.picked(before, 'HOTEL CENTRE', 4)
        self.picked(before, 'Hotel Park', 9)
        self.picked(before, 'Nobody Inn', 0)
        self.picked(self.event_in('Berlin', years=-1), 'Hotel Spree', 50)
        self.picked(self.event_in('Nuremberg', years=2), 'Hotel Future', 50)
        self.assertEqual(self.names(self.next), [('Hotel Park', 9), ('Hotel Centre', 5)])
        # The details come from the newest event, and a hotel that was asked already is not offered again.
        self.assertEqual(services.popular_hotels(self.next)[1]['hotel'], self.hotel)
        self.picked(self.next, 'hotel park', 0)
        self.assertEqual(self.names(self.next), [('Hotel Centre', 5)])

    def test_events_without_a_city_have_nothing_in_common(self):
        self.picked(self.event_in('', years=-1), 'Hotel Anywhere', 5)
        self.assertEqual(self.names(self.event_in('', years=1)), [])

    def test_the_organiser_can_ask_one_again_with_the_form_filled_in(self):
        LodgingInquiry.objects.filter(pk=self.hotel.pk).update(picks=1)
        self.client.force_login(self.organiser)
        page = self.client.get(self.url)
        self.assertContains(page, 'Picked by 1 person')
        self.assertIsNone(page.context['form'].initial.get('hotel_name'))
        form = self.client.get(self.url, {'again': self.hotel.pk}).context['form']
        self.assertEqual((form.initial['hotel_name'], form.initial['contact_email']), ('Hotel Centre', 'desk@hotel.example'))
        # Whether it meets the policy is for this organiser to say, and a hotel from elsewhere is not filled in.
        self.assertFalse(form.initial.get('meets_policy'))
        elsewhere = self.picked(self.event_in('Berlin', years=-1), 'Hotel Spree', 50)
        self.assertIsNone(self.client.get(self.url, {'again': elsewhere.pk}).context['form'].initial.get('hotel_name'))



class ToastTests(LodgingBase):
    def test_django_messages_render_as_toasts(self):
        self.client.force_login(self.organiser)
        response = self.client.post(reverse('lodging_send', args=[self.event.pk, self.hotel.pk]), follow=True)
        page = response.content.decode()
        self.assertIn('data-toast-stack', page)
        self.assertIn('alert-success', page)
        self.assertIn('toast.js', page)


class ConsumerTests(TransactionTestCase):
    def setUp(self):
        self.event = make_event()
        self.organiser = make_user('org2', [])
        self.member = make_requester('member')
        self.outsider = make_requester('outsider')
        self.room = Room.objects.create(name='R', event=self.event, created_by=self.organiser)
        self.room.members.add(self.member)
        services.post_system_message(self.room, 'Welcome', 'info')

    def communicator(self, user, room=None):
        room = room or self.room
        app = URLRouter(websocket_urlpatterns)
        comm = WebsocketCommunicator(app, f'/ws/chat/{room.pk}/')
        comm.scope['user'] = user
        return comm

    @override_settings(TWO_FACTOR_ENFORCED=True)
    async def test_a_member_who_has_not_passed_two_step_is_refused(self):
        comm = self.communicator(self.member)
        comm.scope['session'] = {}
        connected, _ = await comm.connect()
        self.assertFalse(connected)

    @override_settings(TWO_FACTOR_ENFORCED=True)
    async def test_a_member_who_passed_two_step_gets_in(self):
        device = await self.member.staticdevice_set.acreate(name='codes')
        comm = self.communicator(self.member)
        comm.scope['session'] = {'otp_device_id': device.persistent_id}
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        await comm.disconnect()

    async def test_a_member_gets_history_marked_as_history(self):
        comm = self.communicator(self.member)
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        first = await comm.receive_json_from()
        self.assertTrue(first['history'])
        self.assertEqual(first['name'], 'Marvin')
        self.assertEqual(first['initial'], 'M')
        self.assertTrue(first['is_system'])
        await comm.disconnect()

    async def test_a_non_member_is_refused(self):
        comm = self.communicator(self.outsider)
        connected, code = await comm.connect()
        self.assertFalse(connected)

    async def test_a_message_is_logged_and_broadcast(self):
        from asgiref.sync import sync_to_async
        comm = self.communicator(self.member)
        await comm.connect()
        await comm.receive_json_from()
        await comm.send_json_to({'body': 'hello'})
        got = await comm.receive_json_from()
        self.assertEqual(got['body'], 'hello')
        self.assertEqual(got['name'], 'Test')          # first name, not the username
        self.assertEqual(got['initial'], 'T')
        self.assertEqual(got['user_id'], self.member.pk)
        self.assertNotIn('sender', got)
        self.assertEqual(await sync_to_async(Message.objects.filter(body='hello').count)(), 1)
        await comm.disconnect()

    async def test_leaving_disconnects_that_person(self):
        from asgiref.sync import sync_to_async
        from chat.consumers import remove_from_room
        comm = self.communicator(self.member)
        await comm.connect()
        await comm.receive_json_from()
        await sync_to_async(remove_from_room)(self.room, self.member)
        got = await comm.receive_json_from()
        self.assertEqual(got['type'], 'left')
        await comm.disconnect()


class DisplayNameTests(TestCase):
    def test_first_name_then_username(self):
        from chat.people import display_name, person
        named = make_user('named', [])
        named.first_name = '  Ana '
        self.assertEqual(display_name(named), 'Ana')
        self.assertEqual(person(named)['initial'], 'A')
        named.first_name = ''
        self.assertEqual(display_name(named), 'named')
        self.assertEqual(person(named)['initial'], 'N')

    def test_the_sidebar_lists_first_names_not_full_names_or_usernames(self):
        event = make_event()
        organiser = make_user('orgx', [])
        organiser.first_name, organiser.last_name = 'Olga', 'Secretname'
        organiser.save()
        event.organizers.add(organiser)
        LodgingInquiry.objects.create(
            event=event, hotel_name='H', contact_email='h@h.example', meets_policy=True,
            asked_check_in=event.start_date, asked_check_out=event.end_date, asked_guests=1)
        room = services.open_room(event, organiser)
        self.client.force_login(organiser)
        page = self.client.get(reverse('chat-room', args=[room.pk])).content.decode()
        # Only the chat's own member list: the site's account menu shows the viewer's full name.
        self.assertIn('<p class="opacity-70 mt-1">Olga</p>', page)


class PolicyAndPriceTests(LodgingBase):
    def page(self):
        return reverse('lodging_accommodation', args=[self.event.pk])

    def add(self, **extra):
        data = {'hotel_name': 'Ibis', 'contact_email': 'desk@ibis.example', 'asked_check_in': '2027-06-13',
                'asked_check_out': '2027-06-17', 'asked_guests': '2', 'asked_currency': 'EUR', 'asked_rate': '85'}
        data.update(extra)
        self.client.force_login(self.organiser)
        return self.client.post(self.page(), data)

    # --- the price we ask about

    def test_the_organiser_must_give_one_price(self):
        self.add(asked_rate='')
        self.assertFalse(self.event.lodging_inquiries.filter(hotel_name='Ibis').exists())
        self.add(asked_rate='0')
        self.assertFalse(self.event.lodging_inquiries.filter(hotel_name='Ibis').exists())
        self.add()
        self.assertEqual(self.event.lodging_inquiries.get(hotel_name='Ibis').asked_rate, Decimal('85'))

    def test_there_is_no_price_range_to_fill_in(self):
        self.client.force_login(self.organiser)
        page = self.client.get(self.page()).content.decode()
        self.assertIn('Price per night you checked', page)
        self.assertNotIn('asked_rate_max', page)
        self.assertNotIn('asked_rate_min', page)

    def test_the_email_asks_the_hotel_to_confirm_one_price(self):
        self.sent_hotel()
        message = mail.outbox[0]
        for text in (message.body, message.alternatives[0][0]):
            self.assertIn('Rate we have checked', text)
            self.assertIn('80 EUR', text)
            self.assertNotIn('80 to', text)
            self.assertIn('confirm the rate above', text)

    def test_the_hotel_sees_our_price_filled_in_and_can_give_its_own(self):
        self.sent_hotel()
        page = self.client.get(reverse('lodging_respond', args=[self.hotel.token])).content.decode()
        self.assertIn('Rate we have checked: 80 EUR per night', page)
        self.assertIn('value="80.00"', page)         # the field starts from our price
        response = self.client.post(reverse('lodging_respond', args=[self.hotel.token]),
                                    offer_data(nightly_rate_min='92', nightly_rate_max='120'))
        self.assertEqual(response.status_code, 200)
        self.hotel.refresh_from_db()
        self.assertEqual((self.hotel.nightly_rate_min, self.hotel.nightly_rate_max), (Decimal('92'), Decimal('120')))
        self.assertEqual(self.hotel.asked_rate, Decimal('80'))       # what we asked is kept as asked

    # --- the policy

    def test_a_hotel_starts_out_not_marked(self):
        self.add()
        self.assertFalse(self.event.lodging_inquiries.get(hotel_name='Ibis').meets_policy)

    def test_the_chat_needs_one_hotel_marked_as_meeting_the_policy(self):
        self.hotel.meets_policy = False
        self.hotel.save()
        with self.assertRaises(services.NoPolicyHotel):
            services.open_room(self.event, self.organiser)
        self.client.force_login(self.organiser)
        response = self.client.post(reverse('lodging_open_room', args=[self.event.pk]), follow=True)
        self.assertContains(response, 'Mark at least one hotel as meeting the travel policy')
        self.assertFalse(Room.objects.exists())

    def test_the_button_is_disabled_until_a_hotel_is_marked(self):
        self.hotel.meets_policy = False
        self.hotel.save()
        self.client.force_login(self.organiser)
        page = self.client.get(self.page()).content.decode()
        self.assertIn('Mark at least one hotel as meeting the travel policy to open the group chat', page)
        self.assertIn('disabled title="Mark a hotel as meeting the travel policy first"', page)

    def test_a_declined_or_removed_hotel_does_not_count(self):
        self.hotel.status = LodgingStatus.DECLINED
        self.hotel.save()
        with self.assertRaises(services.NoPolicyHotel):
            services.open_room(self.event, self.organiser)
        self.hotel.status = LodgingStatus.SENT
        self.hotel.closed_at = timezone.now()
        self.hotel.save()
        with self.assertRaises(services.NoPolicyHotel):
            services.open_room(self.event, self.organiser)

    def test_marking_is_for_managers_and_is_audited(self):
        from profile.audit_log import AuditLogEntry
        url = reverse('lodging_policy', args=[self.event.pk, self.hotel.pk])
        self.client.force_login(self.traveller)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.organiser)
        self.client.post(url)
        self.hotel.refresh_from_db()
        self.assertFalse(self.hotel.meets_policy)                     # it was marked; now unmarked
        self.assertTrue(AuditLogEntry.objects.filter(action='lodging.policy_unmarked', target='Hotel Centre').exists())
        self.client.post(url)
        self.hotel.refresh_from_db()
        self.assertTrue(self.hotel.meets_policy)

    def offer(self, hotel, low='95'):
        services.record_offer(hotel, {
            'nightly_rate_min': Decimal(low), 'currency': 'EUR', 'rooms_offered': 5,
            'hold_until': timezone.now() + timedelta(days=3)})

    def other_hotel(self, **extra):
        return LodgingInquiry.objects.create(
            event=self.event, hotel_name='Unvetted Inn', contact_email='x@y.example', status=LodgingStatus.SENT,
            asked_check_in=self.event.start_date, asked_check_out=self.event.end_date, asked_guests=2, **extra)

    def test_travellers_only_see_hotels_the_organiser_marked(self):
        marked = self.sent_hotel()
        self.offer(marked)
        unmarked = self.other_hotel()
        self.offer(unmarked, low='40')
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        page = self.client.get(reverse('chat-room', args=[room.pk])).content.decode()
        self.assertIn('Hotel Centre', page)
        self.assertNotIn('Unvetted Inn', page)

    def test_the_organiser_still_sees_every_hotel(self):
        self.other_hotel()
        self.client.force_login(self.organiser)
        page = self.client.get(self.page()).content.decode()
        self.assertIn('Unvetted Inn', page)
        self.assertIn('Not shown to travellers', page)

    def test_an_unmarked_hotel_cannot_be_voted_for(self):
        self.sent_hotel()
        unmarked = self.other_hotel()
        self.offer(unmarked)
        room = services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        response = self.client.post(reverse('chat-vote', args=[room.pk]), {'choice': str(unmarked.pk)})
        self.assertEqual(response.status_code, 404)

    def test_the_suggested_range_for_travellers_ignores_unmarked_hotels(self):
        marked = self.sent_hotel()
        self.offer(marked, low='95')
        unmarked = self.other_hotel()
        self.offer(unmarked, low='40')
        self.assertEqual(services.suggested_range(self.event)[0], Decimal('40'))
        self.assertEqual(services.suggested_range(self.event, policy_only=True)[0], Decimal('95'))

    def test_the_room_hears_nothing_about_an_unmarked_hotel(self):
        room = services.open_room(self.event, self.organiser)
        before = room.messages.count()
        unmarked = self.other_hotel()
        self.offer(unmarked)
        self.assertEqual(room.messages.count(), before)
        marked = self.sent_hotel()
        self.offer(marked)
        self.assertEqual(room.messages.count(), before + 1)

    def test_a_member_cannot_fetch_an_unmarked_hotels_picture(self):
        unmarked = self.other_hotel(has_thumbnail=True)
        from chat.models import LodgingThumbnail
        LodgingThumbnail.objects.create(inquiry=unmarked, data=b'x')
        services.open_room(self.event, self.organiser)
        self.client.force_login(self.traveller)
        self.assertEqual(self.client.get(reverse('lodging_thumb', args=[unmarked.pk])).status_code, 404)

    def test_the_welcome_claim_is_only_made_for_a_room_with_a_marked_hotel(self):
        room = services.open_room(self.event, self.organiser)
        self.assertIn('meet the travel policy', room.messages.get(is_system=True).body)

    def test_updating_an_open_room_does_not_need_a_marked_hotel(self):
        services.open_room(self.event, self.organiser)
        self.hotel.meets_policy = False
        self.hotel.save()
        services.open_room(self.event, self.organiser)            # no error


class ChannelLayerSettingTests(TestCase):
    def test_without_a_redis_url_the_chat_stays_in_one_process(self):
        from marvin.settings import _channel_layers
        layer = _channel_layers('')['default']
        self.assertEqual(layer['BACKEND'], 'channels.layers.InMemoryChannelLayer')
        self.assertEqual(layer['CONFIG']['group_expiry'], 7 * 86400)

    def test_with_a_redis_url_it_goes_through_redis_under_its_own_prefix(self):
        from marvin.settings import _channel_layers
        layer = _channel_layers('redis://:secret@127.0.0.1:6379/0')['default']
        self.assertEqual(layer['BACKEND'], 'channels_redis.core.RedisChannelLayer')
        self.assertEqual(layer['CONFIG']['hosts'], ['redis://:secret@127.0.0.1:6379/0'])
        self.assertEqual(layer['CONFIG']['prefix'], 'marvin')
        self.assertEqual(layer['CONFIG']['group_expiry'], 7 * 86400)

    def test_the_redis_backend_can_be_loaded(self):
        # Catches a missing channels_redis dependency before a deploy does.
        from channels_redis.core import RedisChannelLayer
        RedisChannelLayer(hosts=['redis://127.0.0.1:6379/0'], prefix='marvin')   # does not connect yet


class StartupWarningTests(TestCase):
    MEMORY = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer', 'CONFIG': {}}}
    REDIS = {'default': {'BACKEND': 'channels_redis.core.RedisChannelLayer',
                         'CONFIG': {'hosts': ['redis://:topsecret@10.0.0.5:6380/0']}}}

    def run_check(self, layers, **kw):
        from chat.startup import check_channel_layer
        with self.assertLogs('marvin.chat', 'WARNING') as logs:
            check_channel_layer(layers, **kw)
        return ' '.join(logs.output)

    def test_no_redis_anywhere_says_so_and_what_is_degraded(self):
        out = self.run_check(self.MEMORY, probe=lambda address: False)
        self.assertIn('A local Redis server was not found.', out)
        self.assertIn('Some functions are degraded', out)
        self.assertIn('single worker', out)

    def test_a_running_redis_that_is_not_configured_is_pointed_out(self):
        out = self.run_check(self.MEMORY, probe=lambda address: True)
        self.assertIn('is running on 127.0.0.1:6379 but REDIS_URL is not set', out)

    def test_a_configured_redis_that_does_not_answer_is_reported_without_its_password(self):
        out = self.run_check(self.REDIS, ping=lambda url: 'ConnectionError')
        self.assertIn('10.0.0.5:6380', out)
        self.assertIn('ConnectionError', out)
        self.assertIn('cannot deliver', out)
        self.assertNotIn('topsecret', out)

    def test_a_working_redis_is_silent(self):
        from chat.startup import check_channel_layer
        with self.assertNoLogs('marvin.chat', 'WARNING'):
            check_channel_layer(self.REDIS, ping=lambda url: None)

    def test_the_real_probe_and_ping_fail_quietly_when_nothing_is_there(self):
        from chat import startup
        self.assertFalse(startup._something_listens(('127.0.0.1', 1)))          # nothing on port 1
        self.assertIsNotNone(startup._redis_answers('redis://127.0.0.1:1/0', timeout=0.3))

    def test_the_asgi_module_runs_the_check_with_the_real_settings(self):
        # Loading the ASGI app re-applies Django's logging set-up, which would drop a log
        # capture, so check that the check is called rather than capturing what it says.
        import importlib
        from unittest import mock
        from django.conf import settings
        import marvin.asgi
        with mock.patch('chat.startup.check_channel_layer') as check:
            importlib.reload(marvin.asgi)
        check.assert_called_once_with(settings.CHANNEL_LAYERS, required=settings.REDIS_REQUIRED)


class RedisRequiredTests(TestCase):
    MEMORY = StartupWarningTests.MEMORY
    REDIS = StartupWarningTests.REDIS

    def test_off_by_default(self):
        from django.conf import settings
        self.assertFalse(settings.REDIS_REQUIRED)

    def test_required_without_a_url_stops_the_settings_loading(self):
        from django.core.exceptions import ImproperlyConfigured
        from marvin.settings import _channel_layers
        with self.assertRaisesMessage(ImproperlyConfigured, 'REDIS_URL is not'):
            _channel_layers('', required=True)
        _channel_layers('redis://127.0.0.1:6379/0', required=True)   # fine with one
        _channel_layers('', required=False)                           # fine when optional

    def test_required_and_not_answering_refuses_to_start(self):
        from django.core.exceptions import ImproperlyConfigured
        from chat.startup import check_channel_layer
        with self.assertRaises(ImproperlyConfigured) as caught:
            check_channel_layer(self.REDIS, required=True, ping=lambda url: 'ConnectionError')
        self.assertIn('10.0.0.5:6380', str(caught.exception))
        self.assertNotIn('topsecret', str(caught.exception))

    def test_required_but_not_using_redis_refuses_to_start(self):
        from django.core.exceptions import ImproperlyConfigured
        from chat.startup import check_channel_layer
        with self.assertRaises(ImproperlyConfigured):
            check_channel_layer(self.MEMORY, required=True)

    def test_required_and_answering_starts_quietly(self):
        from chat.startup import check_channel_layer
        with self.assertNoLogs('marvin.chat', 'WARNING'):
            check_channel_layer(self.REDIS, required=True, ping=lambda url: None)

    def test_not_required_still_only_warns(self):
        from chat.startup import check_channel_layer
        with self.assertLogs('marvin.chat', 'WARNING'):
            check_channel_layer(self.REDIS, required=False, ping=lambda url: 'ConnectionError')
        with self.assertLogs('marvin.chat', 'WARNING'):
            check_channel_layer(self.MEMORY, required=False, probe=lambda address: False)
