from django.contrib import messages
from django.core.cache import caches
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from profile.audit_log import record as audit
from profile.decorators import get_profile
from tsp.decorators import login_required
from tsp.models import Event

from . import services
from .consumers import remove_from_room
from .forms import DeclineForm, HotelForm, OfferForm
from .models import LodgingInquiry, LodgingStatus, LodgingThumbnail, LodgingVote, Room
from .people import display_name


# --- rooms ------------------------------------------------------------------------

@login_required
def room_list(request):
    rooms = (Room.objects.filter(members=request.user, closed_at__isnull=True)
             .select_related('event').order_by('-created_at'))
    return render(request, 'chat/room_list.html', {'rooms': rooms, 'profile': get_profile(request.user)})


def _hotel_sidebar(room):
    if room.event_id is None:
        return [], {}, None
    inquiries = list(room.event.lodging_inquiries.filter(meets_policy=True, closed_at__isnull=True)
                     .exclude(status=LodgingStatus.DRAFT).order_by('hotel_name'))
    tallies = {row['inquiry']: row['n'] for row in room.votes.values('inquiry').annotate(n=Count('pk'))}
    return inquiries, tallies, services.suggested_range(room.event, policy_only=True)


@login_required
def room(request, room_id):
    room = get_object_or_404(Room, pk=room_id, members=request.user)
    inquiries, tallies, suggested = _hotel_sidebar(room)
    my_vote = room.votes.filter(user=request.user).first()
    options = [
        {'inquiry': i, 'votes': tallies.get(i.pk, 0)} for i in inquiries if i.has_offer
    ]
    return render(request, 'chat/room.html', {
        'room': room,
        'profile': get_profile(request.user),
        'options': options,
        'elsewhere_votes': tallies.get(None, 0),
        'other_hotels': [i for i in inquiries if not i.has_offer],
        'suggested': suggested,
        'my_vote_inquiry': my_vote.inquiry_id if my_vote else None,
        'has_voted': my_vote is not None,
        'member_names': [display_name(u) for u in room.members.order_by('first_name', 'username')],
        'me': request.user.pk,
        'is_organiser': services.can_manage(request.user, get_profile(request.user), room.event) if room.event else False,
    })


@login_required
@require_POST
def room_vote(request, room_id):
    room = get_object_or_404(Room, pk=room_id, members=request.user, closed_at__isnull=True)
    choice = request.POST.get('choice', '')
    if choice == 'elsewhere':
        inquiry = None
    else:
        inquiry = get_object_or_404(
            LodgingInquiry, pk=choice if choice.isdigit() else 0, event=room.event, meets_policy=True,
            status__in=(LodgingStatus.HELD, LodgingStatus.COUNTERED),
        )
    LodgingVote.objects.update_or_create(room=room, user=request.user, defaults={'inquiry': inquiry})
    messages.success(request, 'Your pick is saved.')
    return redirect('chat-room', room_id=room.pk)


@login_required
@require_POST
def room_leave(request, room_id):
    room = get_object_or_404(Room, pk=room_id, members=request.user)
    room.opted_out.add(request.user)
    room.votes.filter(user=request.user).delete()
    remove_from_room(room, request.user)
    messages.info(request, 'You left the group. You can rejoin from your request page.')
    return redirect('dashboard')


@login_required
@require_POST
def room_join(request, event_pk):
    event = get_object_or_404(Event, pk=event_pk)
    room = services.open_room_for(event)
    if room is None or not services.travellers(event).filter(pk=request.user.pk).exists():
        raise PermissionDenied
    room.opted_out.remove(request.user)
    room.members.add(request.user)
    return redirect('chat-room', room_id=room.pk)


# --- the organiser's side -------------------------------------------------------------

def _managed_event(request, pk):
    event = get_object_or_404(Event, pk=pk)
    profile = get_profile(request.user)
    if not services.can_manage(request.user, profile, event):
        raise PermissionDenied
    return event, profile


def _hotel_for(event, pk):
    return get_object_or_404(LodgingInquiry, pk=pk, event=event)


@login_required
def accommodation(request, pk):
    event, profile = _managed_event(request, pk)
    initial = {
        'asked_check_in': event.start_date,
        'asked_check_out': event.end_date,
        'asked_guests': services.travellers(event).count() or None,
        'asked_currency': event.budget_currency,
    }
    popular = services.popular_hotels(event)
    if request.method == 'POST':
        form = HotelForm(request.POST)
        if form.is_valid():
            hotel = form.save(commit=False)
            hotel.event = event
            hotel.save()
            services.schedule_thumbnail(hotel)
            audit('lodging.added', user=request.user, target=hotel.hotel_name, detail=event.name)
            messages.success(request, f'{hotel.hotel_name} added. Send the email when you are ready.')
            return redirect('lodging_accommodation', pk=event.pk)
    else:
        again = next((p['hotel'] for p in popular if str(p['hotel'].pk) == request.GET.get('again')), None)
        if again:
            initial.update(hotel_name=again.hotel_name, hotel_url=again.hotel_url, contact_email=again.contact_email)
        form = HotelForm(initial=initial)
    return render(request, 'chat/accommodation.html', {
        'event': event, 'profile': profile, 'form': form,
        'hotels': event.lodging_inquiries.all(),
        'popular': popular,
        'suggested': services.suggested_range(event),
        'has_policy_hotel': services.policy_hotels(event).exists(),
        'room': services.open_room_for(event),
        'traveller_count': services.travellers(event).count(),
    })


@login_required
@require_POST
def hotel_policy(request, pk, hotel_pk):
    """The organiser says whether a hotel meets the travel policy. Marvin takes their word for it."""
    event, _profile = _managed_event(request, pk)
    hotel = _hotel_for(event, hotel_pk)
    hotel.meets_policy = not hotel.meets_policy
    hotel.save(update_fields=['meets_policy'])
    audit('lodging.policy_marked' if hotel.meets_policy else 'lodging.policy_unmarked',
          user=request.user, target=hotel.hotel_name, detail=event.name)
    messages.success(request, f'{hotel.hotel_name} is {"now shown to the group" if hotel.meets_policy else "no longer shown to the group"}.')
    return redirect('lodging_accommodation', pk=event.pk)


@login_required
@require_POST
def hotel_thumb_refresh(request, pk, hotel_pk):
    event, _profile = _managed_event(request, pk)
    hotel = _hotel_for(event, hotel_pk)
    if hotel.hotel_url:
        services.schedule_thumbnail(hotel)
        messages.info(request, 'Looking for a picture. Reload in a few seconds.')
    else:
        messages.warning(request, 'Add the hotel website first.')
    return redirect('lodging_accommodation', pk=event.pk)


@login_required
def hotel_thumb(request, hotel_pk):
    """The hotel's picture, for the people running the event and the people in its room."""
    hotel = get_object_or_404(LodgingInquiry.objects.select_related('event'), pk=hotel_pk, has_thumbnail=True)
    allowed = (
        services.can_manage(request.user, get_profile(request.user), hotel.event)
        or (hotel.meets_policy and Room.objects.filter(event=hotel.event, members=request.user).exists())
    )
    if not allowed:
        raise Http404
    picture = get_object_or_404(LodgingThumbnail, inquiry=hotel)
    response = HttpResponse(bytes(picture.data), content_type='image/jpeg')
    response['Cache-Control'] = 'private, max-age=86400'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
@require_POST
def hotel_send(request, pk, hotel_pk):
    event, _profile = _managed_event(request, pk)
    hotel = _hotel_for(event, hotel_pk)
    if hotel.status in (LodgingStatus.HELD, LodgingStatus.COUNTERED, LodgingStatus.DECLINED):
        messages.error(request, 'This hotel has already answered.')
        return redirect('lodging_accommodation', pk=event.pk)
    try:
        services.send_inquiry(hotel, request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
    except Exception:
        # The mail server is the likely cause; the hotel stays a draft.
        import logging
        logging.getLogger('marvin.chat').exception('Inquiry email to %s failed', hotel.hotel_name)
        messages.error(request, f'The email to {hotel.hotel_name} could not be sent. Try again shortly.')
    else:
        messages.success(request, f'Asked {hotel.hotel_name} for rooms.')
    return redirect('lodging_accommodation', pk=event.pk)


@login_required
def hotel_answer(request, pk, hotel_pk):
    """The organiser types in what a hotel said by email."""
    event, profile = _managed_event(request, pk)
    hotel = _hotel_for(event, hotel_pk)
    if request.method == 'POST':
        if 'decline' in request.POST:
            services.record_decline(hotel, request.POST.get('reason', ''), entered_by=request.user)
            messages.success(request, f'{hotel.hotel_name} recorded as not available.')
            return redirect('lodging_accommodation', pk=event.pk)
        form = OfferForm(request.POST)
        if form.is_valid():
            services.record_offer(hotel, form.cleaned_data, changes='changes' in request.POST, entered_by=request.user)
            messages.success(request, f'Answer from {hotel.hotel_name} saved.')
            return redirect('lodging_accommodation', pk=event.pk)
    else:
        form = OfferForm(initial={
            'currency': hotel.currency or event.budget_currency,
            'nightly_rate_min': hotel.nightly_rate_min, 'nightly_rate_max': hotel.nightly_rate_max,
            'rooms_offered': hotel.rooms_offered, 'hold_until': hotel.hold_until,
            'breakfast_included': hotel.breakfast_included, 'terms': hotel.terms,
            'group_code': hotel.group_code, 'booking_url': hotel.booking_url, 'note': hotel.note,
        })
    return render(request, 'chat/hotel_answer.html', {'event': event, 'hotel': hotel, 'form': form, 'profile': profile})


@login_required
@require_POST
def hotel_close(request, pk, hotel_pk):
    """Drop a hotel. A draft is deleted; one that was asked is closed, so its answer stays on record."""
    event, _profile = _managed_event(request, pk)
    hotel = _hotel_for(event, hotel_pk)
    if hotel.status == LodgingStatus.DRAFT:
        audit('lodging.deleted', user=request.user, target=hotel.hotel_name, detail=event.name)
        hotel.delete()
    else:
        hotel.closed_at = timezone.now()
        hotel.save(update_fields=['closed_at'])
        audit('lodging.closed', user=request.user, target=hotel.hotel_name, detail=event.name)
    messages.success(request, 'Hotel removed from the list.')
    return redirect('lodging_accommodation', pk=event.pk)


@login_required
@require_POST
def open_group_room(request, pk):
    event, _profile = _managed_event(request, pk)
    try:
        room = services.open_room(event, request.user)
    except services.NoPolicyHotel:
        messages.error(request, 'Mark at least one hotel as meeting the travel policy before opening the group chat.')
        return redirect('lodging_accommodation', pk=event.pk)
    messages.success(request, 'The group chat is open.')
    return redirect('chat-room', room_id=room.pk)


@login_required
@require_POST
def close_group_room(request, pk):
    from .consumers import close_room
    event, _profile = _managed_event(request, pk)
    room = services.open_room_for(event)
    if room:
        close_room(room)
        audit('lodging.room_closed', user=request.user, target=event.name)
        messages.success(request, 'The group chat is closed. The log is kept.')
    return redirect('lodging_accommodation', pk=event.pk)


# --- the hotel's side: no login, the token is the key -----------------------------------

limits = caches['limits']
RESPONSE_LIMIT = 60       # requests
RESPONSE_WINDOW = 3600    # per hour, per address


def _throttled(request):
    ip = request.META.get('REMOTE_ADDR', '?')
    key = f'lodging:{ip}:{int(timezone.now().timestamp()) // RESPONSE_WINDOW}'
    limits.add(key, 0, RESPONSE_WINDOW)
    return limits.incr(key) > RESPONSE_LIMIT


def _hotel_inquiry(request, token):
    """The inquiry for a token, or a 404 that does not say which part was wrong."""
    if _throttled(request):
        raise Http404
    inquiry = LodgingInquiry.objects.select_related('event').filter(token=token).first()
    if inquiry is None or inquiry.status == LodgingStatus.DRAFT:
        raise Http404
    return inquiry


def _hotel_page(request, inquiry, template, **extra):
    response = render(request, template, {'inquiry': inquiry, 'event': inquiry.event, **extra})
    # The link is a secret and the page names a hotel and an event, so no other
    # site is told it. Not 'no-referrer': browsers then send "Origin: null" on
    # the form post and Django's CSRF check refuses it.
    response['Referrer-Policy'] = 'same-origin'
    response['X-Robots-Tag'] = 'noindex'
    response['Cache-Control'] = 'no-store'
    return response


def _hotel_locked(request, inquiry):
    """A page explaining why this link no longer works, or None while it does."""
    if not inquiry.token_is_live:
        return _hotel_page(request, inquiry, 'chat/hotel_closed.html', reason='expired')
    if services.hold_has_lapsed(inquiry):
        return _hotel_page(request, inquiry, 'chat/hotel_closed.html', reason='lapsed')
    return None


def hotel_respond(request, token):
    inquiry = _hotel_inquiry(request, token)
    locked = _hotel_locked(request, inquiry)
    if locked:
        return locked
    changes = request.GET.get('changes') == '1' or 'changes' in request.POST
    if request.method == 'POST':
        form = OfferForm(request.POST)
        if form.is_valid():
            services.record_offer(inquiry, form.cleaned_data, changes=changes)
            return _hotel_page(request, inquiry, 'chat/hotel_thanks.html', declined=False)
    else:
        form = OfferForm(initial={
            'currency': inquiry.currency if inquiry.nightly_rate_min else inquiry.asked_currency,
            # Starts from the price the organiser checked, for the hotel to confirm or change.
            'nightly_rate_min': inquiry.nightly_rate_min or inquiry.asked_rate,
            'nightly_rate_max': inquiry.nightly_rate_max,
            'rooms_offered': inquiry.rooms_offered or inquiry.asked_guests,
            'hold_until': inquiry.hold_until, 'breakfast_included': inquiry.breakfast_included,
            'terms': inquiry.terms, 'group_code': inquiry.group_code,
            'booking_url': inquiry.booking_url, 'note': inquiry.note,
        })
    return _hotel_page(request, inquiry, 'chat/hotel_respond.html', form=form, changes=changes)


def hotel_decline(request, token):
    """Opening this link only shows a button: mail scanners follow links, and must not decline for the hotel."""
    inquiry = _hotel_inquiry(request, token)
    locked = _hotel_locked(request, inquiry)
    if locked:
        return locked
    if request.method == 'POST':
        form = DeclineForm(request.POST)
        if form.is_valid():
            services.record_decline(inquiry, form.cleaned_data['reason'])
            return _hotel_page(request, inquiry, 'chat/hotel_thanks.html', declined=True)
    else:
        form = DeclineForm()
    return _hotel_page(request, inquiry, 'chat/hotel_decline.html', form=form)
