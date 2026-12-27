"""Browser push notifications via django-webpush.

Who is told about a state change lives in profile/services/recipients.py,
shared with email. Comments and internal notes are routed here.
"""

from __future__ import annotations

import json
import logging
import re

from django.conf import settings
from django.contrib.auth.models import User
from django.urls import reverse

from profile.models import muted
from profile.services.recipients import comment_recipients, state_change_recipients
from tsp.models import RequestState, TravelRequest

logger = logging.getLogger('marvin.webpush')

# Where browsers receive alerts: Chrome and those built on it, Firefox, Safari and Edge. Anyone signed in can
# post an address, and any other one could make Marvin call it, and wait for it, on someone else's page.
PUSH_SERVICE = re.compile(
    r'https://(fcm\.googleapis\.com|jmt17\.google\.com|updates\.push\.services\.mozilla\.com|web\.push\.apple\.com'
    r'|[a-z0-9.-]+\.notify\.windows\.com)/')
PUSH_TIMEOUT = 5  # seconds to connect, and again to wait for an answer
MAX_BROWSERS = 10  # the newest ones a person subscribed


def absolute_url(path: str) -> str:
    """Build a full URL from a path using ``settings.WEBPUSH_APP_BASE_URL``."""
    base = getattr(settings, 'WEBPUSH_APP_BASE_URL', '').rstrip('/')
    if not path.startswith('/'):
        path = f'/{path}'
    return f'{base}{path}'


def _send_to_browser(subscription, payload: str, ttl: int) -> None:
    """Send to one subscribed browser, and forget it once its push service says it is gone."""
    from pywebpush import WebPushException, webpush

    vapid = settings.WEBPUSH_SETTINGS
    try:
        webpush(
            {'endpoint': subscription.endpoint, 'keys': {'p256dh': subscription.p256dh, 'auth': subscription.auth}},
            payload, ttl=ttl, timeout=PUSH_TIMEOUT, vapid_private_key=vapid['VAPID_PRIVATE_KEY'],
            vapid_claims={'sub': f"mailto:{vapid['VAPID_ADMIN_EMAIL']}"},
        )
    except WebPushException as exc:
        if exc.response is None or exc.response.status_code != 410:
            raise
        subscription.delete()


def send_push_to_user(
    user: User,
    *,
    head: str,
    body: str,
    url: str | None = None,
    ttl: int = 86400,
    kind: str | None = None,
) -> None:
    """
    Send a web push to every browser ``user`` subscribed, when notifications are enabled.

    No-op for inactive users, disabled preferences, or missing subscriptions.
    """
    if not user or not user.is_active or muted(user, kind):
        return
    payload = {'head': head, 'body': body}
    if url:
        payload['url'] = url
    # Subscribing a browser is how someone turns alerts on.
    for info in user.webpush_info.select_related('subscription').order_by('-pk')[:MAX_BROWSERS]:
        if not PUSH_SERVICE.match(info.subscription.endpoint):
            continue
        try:
            _send_to_browser(info.subscription, json.dumps(payload), ttl)
        except Exception:
            # The person's other browsers still get theirs.
            logger.exception('Push notification failed for user %s', user.pk)


def send_push_to_group(
    group_name: str,
    *,
    head: str,
    body: str,
    url: str | None = None,
    exclude_user: User | None = None,
    ttl: int = 86400,
    kind: str | None = None,
) -> None:
    """Send the same push payload to every member of a Django auth group."""
    from django.contrib.auth.models import Group

    try:
        group = Group.objects.get(name=group_name)
    except Group.DoesNotExist:
        return

    users = group.user_set.select_related('profile')
    if exclude_user is not None:
        users = users.exclude(pk=exclude_user.pk)

    for user in users:
        send_push_to_user(user, head=head, body=body, url=url, ttl=ttl, kind=kind)


def _request_label(travel_request: TravelRequest) -> str:
    """Short human-readable label for push notification body text."""
    return f'{travel_request.reference} · {travel_request.event.name}'


def _request_url(travel_request: TravelRequest) -> str:
    """Absolute URL to the travel request detail page for click-through."""
    path = reverse('request_detail', kwargs={'pk': travel_request.pk})
    return absolute_url(path)


# Title and body for each state. The recipients come from state_change_recipients.
PUSH_TEXT = {
    RequestState.SUBMITTED: ('New travel request', '{label} was submitted for review.'),
    RequestState.APPROVED: ('Request approved', '{label} was approved by the committee.'),
    RequestState.REJECTED: ('Request rejected', '{label} was rejected.{detail}'),
    RequestState.ACCEPTED: ('Request accepted', '{label} was accepted by the requester.'),
    RequestState.SUBMITTED_FOR_PAYMENT: ('Ready for payment', '{label} was submitted for reimbursement.'),
    RequestState.PAID: ('Payment processed', 'Reimbursement for {label} has been processed.'),
}


def notify_request_state_change(
    travel_request: TravelRequest,
    from_state: str | None,
    to_state: str,
    actor: User,
    notes: str = '',
) -> None:
    """Push to whoever needs to act next, the same people the email goes to."""
    recipients = state_change_recipients(travel_request, from_state, to_state, actor)
    if not recipients:
        return
    label = _request_label(travel_request)
    if to_state == RequestState.CANCELLED:
        by = 'requester' if getattr(actor, 'pk', None) == travel_request.user_id else 'committee'
        head, body = 'Request cancelled', f'{label} was cancelled by the {by}.'
    else:
        head, body = PUSH_TEXT[to_state]
        body = body.format(label=label, detail=f' Notes: {notes}' if notes else '')
    url = _request_url(travel_request)
    for user in recipients:
        send_push_to_user(user, kind=to_state, head=head, body=body, url=url)


def notify_request_comment(travel_request: TravelRequest, actor: User, internal: bool = False) -> None:
    """Notify the other party when a comment is added to a travel request."""
    name = actor.get_full_name() or actor.username
    label = _request_label(travel_request)
    head, body, kind = (
        ('New internal note', f'{name} added an internal note on {label}.', 'internal_note') if internal
        else ('New comment', f'{name} commented on {label}.', 'comment')
    )
    for user in comment_recipients(travel_request, actor, internal):
        send_push_to_user(user, kind=kind, head=head, body=body, url=_request_url(travel_request))
