"""Asking hotels for rooms, recording what they answer, and keeping the room informed.

Marvin never books. It emails hotels to ask for availability and a courtesy
hold, records the answers, and gives the travellers a place to talk.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Count, F
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from profile.audit_log import record as audit
from tsp.models import Event, RequestState, TravelRequest

from .models import LodgingInquiry, LodgingStatus, LodgingThumbnail, Message, Room
from .people import MARVIN

logger = logging.getLogger('marvin.chat')

# A request in one of these states is a person who is going.
GOING_STATES = (
    RequestState.APPROVED,
    RequestState.ACCEPTED,
    RequestState.SUBMITTED_FOR_PAYMENT,
    RequestState.PAID,
)


def travellers(event):
    """The people going to ``event``."""
    ids = TravelRequest.objects.filter(event=event, state__in=GOING_STATES).values('user_id')
    return User.objects.filter(pk__in=ids, is_active=True)


def can_manage(user, profile, event) -> bool:
    """The committee and the event's organisers run its accommodation."""
    return bool(profile.is_tsp or event.is_organised_by(user))


def _absolute(name, **kwargs) -> str:
    base = getattr(settings, 'SITE_BASE_URL', '').rstrip('/')
    return f"{base}{reverse(name, kwargs=kwargs)}"


def response_urls(inquiry) -> dict:
    return {
        'available': _absolute('lodging_respond', token=inquiry.token),
        'changes': _absolute('lodging_respond', token=inquiry.token) + '?changes=1',
        'declined': _absolute('lodging_decline', token=inquiry.token),
    }


# --- the room ---------------------------------------------------------------

def post_system_message(room, text, level='info'):
    """Log a notice from Marvin and show it to everyone in the room."""
    msg = Message.objects.create(room=room, body=text[:4000], is_system=True, level=level)
    try:
        async_to_sync(get_channel_layer().group_send)(
            f'chat_{room.pk}',
            {'type': 'chat.message', 'id': msg.pk, **MARVIN, 'body': msg.body,
             'is_system': True, 'level': level, 'created_at': msg.created_at.isoformat()},
        )
    except Exception:
        # The log is what matters; people see the notice on their next visit.
        logger.exception('Could not broadcast a notice to room %s', room.pk)
    return msg


def open_room_for(event):
    return Room.objects.filter(event=event, closed_at__isnull=True).first()


class NoPolicyHotel(Exception):
    """The organiser has not marked any hotel as meeting the travel policy."""


def policy_hotels(event):
    """Hotels the organiser vouches for that are still in play."""
    return event.lodging_inquiries.filter(meets_policy=True, closed_at__isnull=True).exclude(
        status=LodgingStatus.DECLINED)


@transaction.atomic
def open_room(event, organiser):
    """Open the event's accommodation room, or bring the open one up to date."""
    room = open_room_for(event)
    created = room is None
    if created and not policy_hotels(event).exists():
        raise NoPolicyHotel
    if created:
        room = Room.objects.create(
            name=f'{event.name}: where to stay', event=event, created_by=organiser,
        )
    skip = set(room.opted_out.values_list('pk', flat=True))
    people = set(travellers(event).values_list('pk', flat=True))
    people |= set(event.organizers.values_list('pk', flat=True))
    people.add(organiser.pk)
    room.members.add(*(people - skip))
    if created:
        post_system_message(
            room,
            "We've picked some hotels near the event that meet the travel policy criteria. "
            "You can discuss it with the group here. The hotels' answers and rates will appear "
            "here. Marvin does not book anything: each of you books and pays the hotel "
            "yourself, and a hold is only a courtesy that can lapse.",
        )
    audit('lodging.room_opened' if created else 'lodging.room_updated', user=organiser, target=event.name)
    return room


def suggested_range(event, policy_only=False):
    """(low, high, currency) over the hotels that offered rooms, or None."""
    hotels = event.lodging_inquiries.filter(meets_policy=True) if policy_only else event.lodging_inquiries.all()
    offers = [i for i in hotels if i.has_offer and i.nightly_rate_min is not None]
    if not offers or len({i.currency for i in offers}) != 1:
        return None
    low = min(i.nightly_rate_min for i in offers)
    high = max(i.nightly_rate_max or i.nightly_rate_min for i in offers)
    return low, high, offers[0].currency


# --- emailing hotels ---------------------------------------------------------

def _inquiry_context(inquiry, organiser, reminder=False):
    return {
        'inquiry': inquiry,
        'event': inquiry.event,
        'organiser': organiser,
        'organiser_name': organiser.get_full_name() or organiser.get_username(),
        'urls': response_urls(inquiry),
        'reminder': reminder,
        'nights': (inquiry.asked_check_out - inquiry.asked_check_in).days,
    }


def _send_inquiry_email(inquiry, organiser, *, reminder=False):
    context = _inquiry_context(inquiry, organiser, reminder)
    subject = ('Reminder: ' if reminder else '') + (
        f'Rooms for a group of {inquiry.asked_guests}, '
        f'{inquiry.asked_check_in:%-d %b} to {inquiry.asked_check_out:%-d %b %Y}'
    )
    message = EmailMultiAlternatives(
        subject=subject,
        body=render_to_string('email/lodging_inquiry.txt', context),
        to=[inquiry.contact_email],
        reply_to=[organiser.email] if organiser.email else None,
    )
    message.attach_alternative(render_to_string('email/lodging_inquiry.html', context), 'text/html')
    message.send()


def send_inquiry(inquiry, organiser):
    """Email the hotel and start the clock. Raises if the mail cannot be sent."""
    if not (inquiry.asked_check_in and inquiry.asked_check_out and inquiry.asked_guests):
        raise ValueError('Dates and number of guests are needed before asking a hotel.')
    _send_inquiry_email(inquiry, organiser)
    now = timezone.now()
    first = inquiry.status == LodgingStatus.DRAFT
    inquiry.sent_at = now
    inquiry.last_reminder_at = None
    inquiry.token_expires_at = now + LodgingInquiry.TOKEN_LIFETIME
    inquiry.closed_at = None
    if first or inquiry.status in (LodgingStatus.NO_REPLY,):
        inquiry.status = LodgingStatus.SENT
    inquiry.save()
    audit('lodging.sent' if first else 'lodging.resent', user=organiser,
          target=inquiry.hotel_name, detail=inquiry.event.name)


# --- hotel answers ------------------------------------------------------------

def hold_has_lapsed(inquiry) -> bool:
    return bool(inquiry.hold_until and inquiry.hold_until <= timezone.now() and inquiry.has_offer) \
        or inquiry.status == LodgingStatus.EXPIRED


def _notice(inquiry, text, level='info'):
    # Travellers only hear about hotels the organiser has put forward.
    room = open_room_for(inquiry.event)
    if room and inquiry.meets_policy:
        post_system_message(room, text, level)


@transaction.atomic
def record_offer(inquiry, cleaned, *, changes=False, entered_by=None):
    """Store a hotel's offer. ``cleaned`` is the response form's cleaned data."""
    inquiry.nightly_rate_min = cleaned['nightly_rate_min']
    inquiry.nightly_rate_max = cleaned.get('nightly_rate_max')
    inquiry.currency = cleaned['currency']
    inquiry.rooms_offered = cleaned['rooms_offered']
    inquiry.hold_until = cleaned['hold_until']
    inquiry.breakfast_included = bool(cleaned.get('breakfast_included'))
    inquiry.terms = cleaned.get('terms', '')
    inquiry.group_code = cleaned.get('group_code', '')
    inquiry.booking_url = cleaned.get('booking_url', '')
    inquiry.note = cleaned.get('note', '')
    inquiry.decline_reason = ''
    inquiry.status = LodgingStatus.COUNTERED if changes else LodgingStatus.HELD
    inquiry.responded_at = timezone.now()
    inquiry.entered_by = entered_by
    inquiry.warned_24h = inquiry.warned_6h = False
    inquiry.save()
    audit('lodging.answered', user=entered_by, target=inquiry.hotel_name,
          detail=f'{inquiry.get_status_display()}: {inquiry.rate_text}, hold until {inquiry.hold_until:%Y-%m-%d %H:%M} UTC')
    _notice(
        inquiry,
        f'{inquiry.hotel_name} replied: {inquiry.rate_text} a night, '
        f'{inquiry.rooms_offered} room{"s" if inquiry.rooms_offered != 1 else ""}, '
        f'holding until {inquiry.hold_until:%a %-d %b %H:%M} UTC.'
        + (' They suggested changes to what was asked.' if changes else ''),
        'success',
    )


@transaction.atomic
def record_decline(inquiry, reason='', *, entered_by=None):
    inquiry.status = LodgingStatus.DECLINED
    inquiry.decline_reason = reason[:300]
    inquiry.responded_at = timezone.now()
    inquiry.entered_by = entered_by
    inquiry.save()
    audit('lodging.declined', user=entered_by, target=inquiry.hotel_name, detail=reason[:300])
    _notice(inquiry, f'{inquiry.hotel_name} has no rooms for these dates.', 'info')


# --- hotel pictures -------------------------------------------------------------

def fetch_thumbnail(inquiry_pk) -> bool:
    """Fetch and keep the picture for one hotel. Always records that it tried."""
    from . import thumbnails
    inquiry = LodgingInquiry.objects.filter(pk=inquiry_pk).first()
    if inquiry is None:
        return False
    data = thumbnails.make_thumbnail(inquiry.hotel_url) if inquiry.hotel_url else None
    if data:
        LodgingThumbnail.objects.update_or_create(inquiry=inquiry, defaults={'data': data})
    else:
        LodgingThumbnail.objects.filter(inquiry=inquiry).delete()
    inquiry.has_thumbnail = bool(data)
    inquiry.thumbnail_checked_at = timezone.now()
    inquiry.save(update_fields=['has_thumbnail', 'thumbnail_checked_at'])
    return bool(data)


def _fetch_in_background(inquiry_pk):
    from django.db import connection
    try:
        fetch_thumbnail(inquiry_pk)
    except Exception:
        logger.exception('Thumbnail for inquiry %s failed', inquiry_pk)
    finally:
        connection.close()


def schedule_thumbnail(inquiry):
    """Fetch the picture after the current request commits, without making anyone wait."""
    if not inquiry.hotel_url:
        return
    import threading
    transaction.on_commit(lambda: threading.Thread(
        target=_fetch_in_background, args=(inquiry.pk,), daemon=True, name='lodging-thumbnail',
    ).start())


@transaction.atomic
def delete_finished_rooms(today):
    """Delete an event's rooms once its claims have closed and none of its requests still awaits payment.

    The privacy policy and terms (section 7.3) promise this. Until claims close people can still send one in, so
    more payments may follow. The messages, the members, who opted out and who picked what all go. Only how many
    people picked each hotel is kept, for ``popular_hotels``.
    """
    unpaid = TravelRequest.objects.filter(state=RequestState.SUBMITTED_FOR_PAYMENT).values('event')
    past = Event.objects.filter(end_date__lt=today).exclude(pk__in=unpaid)
    finished = [event.pk for event in past if event.reimbursement_deadline() < today]
    rooms = Room.objects.filter(event__in=finished)
    for hotel in LodgingInquiry.objects.filter(votes__room__in=rooms).annotate(picked_by=Count('votes')):
        LodgingInquiry.objects.filter(pk=hotel.pk).update(picks=F('picks') + hotel.picked_by)
    Message.objects.filter(room__in=rooms).delete()
    return rooms.delete()[1].get('chat.Room', 0)


# --- hotels people liked before ---------------------------------------------------

def _city(event) -> str:
    """The town in a location typed by hand, such as "Prague, Czechia"."""
    return event.location.split(',')[0].strip().casefold()


def popular_hotels(event) -> list[dict]:
    """Up to five hotels that travellers picked at earlier events in the same city, the most picked first."""
    city = _city(event)
    earlier = [e.pk for e in Event.objects.filter(end_date__lt=event.start_date) if city and _city(e) == city]
    asked = {name.casefold() for name in event.lodging_inquiries.values_list('hotel_name', flat=True)}
    found = {}
    # The newest event comes first and gives the details; the picks of all years are added up.
    for hotel in (LodgingInquiry.objects.filter(event__in=earlier).annotate(picked_by=F('picks') + Count('votes'))
                  .filter(picked_by__gt=0).select_related('event').order_by('-event__end_date')):
        if hotel.hotel_name.casefold() not in asked:
            found.setdefault(hotel.hotel_name.casefold(), {'hotel': hotel, 'picks': 0})['picks'] += hotel.picked_by
    return sorted(found.values(), key=lambda f: -f['picks'])[:5]


# --- the clock ------------------------------------------------------------------

def run_housekeeping(now=None):
    """Remind quiet hotels once, give up on them later, and warn as holds run out."""
    now = now or timezone.now()
    done = {'reminded': 0, 'no_reply': 0, 'warned': 0, 'expired': 0, 'pictures': 0, 'rooms_deleted': 0}

    # A safety net for pictures never tried, for instance if the server restarted mid-fetch.
    for inq in LodgingInquiry.objects.filter(thumbnail_checked_at__isnull=True).exclude(hotel_url='')[:10]:
        done['pictures'] += int(fetch_thumbnail(inq.pk))

    for inq in LodgingInquiry.objects.filter(status=LodgingStatus.SENT, closed_at__isnull=True):
        if inq.last_reminder_at is None and inq.sent_at and now >= inq.sent_at + LodgingInquiry.REMINDER_AFTER:
            organiser = inq.created_by
            if organiser is None:
                continue
            try:
                _send_inquiry_email(inq, organiser, reminder=True)
            except Exception:
                logger.exception('Reminder to %s failed', inq.hotel_name)
                continue
            inq.last_reminder_at = now
            inq.save(update_fields=['last_reminder_at'])
            done['reminded'] += 1
        elif inq.last_reminder_at and now >= inq.last_reminder_at + LodgingInquiry.REMINDER_AFTER:
            inq.status = LodgingStatus.NO_REPLY
            inq.save(update_fields=['status'])
            _notice(inq, f'No reply from {inq.hotel_name}.', 'info')
            done['no_reply'] += 1

    offers = LodgingInquiry.objects.filter(
        status__in=(LodgingStatus.HELD, LodgingStatus.COUNTERED), hold_until__isnull=False,
    )
    for inq in offers:
        left = inq.hold_until - now
        if left <= timedelta(0):
            inq.status = LodgingStatus.EXPIRED
            inq.save(update_fields=['status'])
            _notice(inq, f'The hold at {inq.hotel_name} has expired. Rooms may now be released.', 'warning')
            done['expired'] += 1
        elif left <= timedelta(hours=6) and not inq.warned_6h:
            inq.warned_6h = inq.warned_24h = True
            inq.save(update_fields=['warned_6h', 'warned_24h'])
            _notice(inq, f'The hold at {inq.hotel_name} ends in under 6 hours. Book directly with the hotel to keep the rate.', 'warning')
            done['warned'] += 1
        elif left <= timedelta(hours=24) and not inq.warned_24h:
            inq.warned_24h = True
            inq.save(update_fields=['warned_24h'])
            _notice(inq, f'The hold at {inq.hotel_name} ends in under 24 hours.', 'warning')
            done['warned'] += 1
    done['rooms_deleted'] = delete_finished_rooms(now.date())
    return done
