"""Which travel requests a person may see, and why. The one place that decides it."""

from django.db.models import Case, CharField, Q, Value, When

from tsp.models import Event, RequestState, TravelRequest

OWN, COMMITTEE, FINANCE, ORGANISER = 'own', 'committee', 'finance', 'organiser'
REASON_LABELS = {OWN: 'Mine', COMMITTEE: 'Committee', FINANCE: 'Finance', ORGANISER: 'Organiser'}


def visible_requests(user, profile):
    """
    Every request ``user`` may see, each with a ``reason``: own, committee, finance or organiser.

    The committee and finance see all of them. An organiser sees their events' submitted
    requests, never drafts. Anyone else sees their own. When several reasons apply the
    strongest is given: own, then committee, then finance, then organiser.
    """
    requests = TravelRequest.objects.select_related('user', 'event')
    own = Q(user=user)
    if profile.is_tsp:
        other, rows = COMMITTEE, requests
    elif profile.is_finance:
        other, rows = FINANCE, requests
    else:
        other = ORGANISER
        organised = Q(event__in=Event.organised_by(user)) & ~Q(state=RequestState.DRAFT)
        rows = requests.filter(own | organised)
    return rows.annotate(reason=Case(
        When(own, then=Value(OWN)), default=Value(other), output_field=CharField()))


def sees_others(user, profile):
    """True when ``visible_requests`` can hold someone else's request."""
    return profile.is_committee or Event.organised_by(user).exists()
