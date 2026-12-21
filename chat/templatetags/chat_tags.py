from django import template
from django.utils import timezone

from chat import services
from chat.models import LodgingStatus, Room

register = template.Library()


def _summary(event):
    """What the group has to choose from, for a card."""
    now = timezone.now()
    offers = [i for i in event.lodging_inquiries.filter(meets_policy=True)
              if i.status in (LodgingStatus.HELD, LodgingStatus.COUNTERED)]
    holds = [i.hold_until for i in offers if i.hold_until and i.hold_until > now]
    soonest = min(holds) if holds else None
    return {
        'offer_count': len(offers),
        'soonest_hold': soonest,
        'hold_hours': int((soonest - now).total_seconds() // 3600) if soonest else None,
        'suggested': services.suggested_range(event, policy_only=True),
    }


@register.inclusion_tag('chat/_stay_cards.html', takes_context=True)
def stay_cards(context):
    user = context['request'].user
    rooms = Room.objects.filter(members=user, closed_at__isnull=True, event__isnull=False).select_related('event')
    return {'items': [{'room': room, **_summary(room.event)} for room in rooms]}


@register.inclusion_tag('chat/_stay_request_card.html', takes_context=True)
def stay_request_card(context, travel_request):
    user = context['request'].user
    if travel_request.user_id != user.id or travel_request.state not in services.GOING_STATES:
        return {'show': False}
    room = services.open_room_for(travel_request.event)
    if room is None:
        return {'show': False}
    return {
        'show': True,
        'room': room,
        'event': travel_request.event,
        'is_member': room.members.filter(pk=user.pk).exists(),
        'member_count': room.members.count(),
        'csrf_token': context.get('csrf_token'),
        **_summary(travel_request.event),
    }
