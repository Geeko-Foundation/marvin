"""What the funds app asks the travel programme before it closes an event's account."""

from django.utils.text import slugify

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from payments.models import PaymentRecord
from tsp.models import Event, RequestState, SETTLED_PAYMENT_STATUSES, TravelRequest

def account_name(event, currency: str) -> str:
    """``DE-EUR:opensuse-conference``: country, currency, then the event's name as a slug.

    An event with no country yet gets ``XX``, so it can still be funded and renamed in the provider.
    """
    country = (event.country or 'XX').upper()
    return f'{country}-{currency.upper()}:{slugify(event.name)}'


# A request in these states still has money to pay out.
_STILL_TO_PAY = (RequestState.APPROVED, RequestState.ACCEPTED, RequestState.SUBMITTED_FOR_PAYMENT)
_ENDED_PAYMENT_STATUSES = (*SETTLED_PAYMENT_STATUSES, 'failed', 'cancelled')


def open_payments(event) -> list[str]:
    """Reasons an event's account cannot be closed: requests or payments not yet finished."""
    reasons = []
    unpaid = TravelRequest.objects.filter(event=event, state__in=_STILL_TO_PAY).count()
    if unpaid:
        reasons.append(f'{unpaid} request(s) are approved or waiting for payment')
    ids = list(TravelRequest.objects.filter(event=event).values_list('pk', flat=True))
    if ids:
        in_flight = (
            PaymentRecord.objects.filter(content_type__app_label='tsp', content_type__model='travelrequest',
                                         object_id__in=ids)
            .exclude(status__in=_ENDED_PAYMENT_STATUSES).count()
        )
        if in_flight:
            reasons.append(f'{in_flight} payment(s) are still being sent')
    return reasons


def event_budget(event):
    """The event's budget as ``(amount, currency)``, or None when the committee has not set one."""
    if event.budget is None:
        return None
    return event.budget, event.budget_currency


def inbound_events() -> list[dict]:
    """Events that can still take donations (not yet over), with their last day and budget currency."""
    events = Event.objects.filter(end_date__gte=timezone.localdate()).order_by('start_date', 'name')
    return [{'owner': e, 'end': e.end_date, 'currency': e.budget_currency} for e in events]


def fundable_events() -> list[dict]:
    """Events finance may set up funding for: not finished more than the donation window ago."""
    cutoff = timezone.localdate() - timedelta(days=getattr(settings, 'FUNDS_WINDOW_DAYS', 45))
    events = Event.objects.filter(end_date__gte=cutoff).order_by('-start_date', 'name')
    return [
        {'owner': e, 'currency': e.budget_currency, 'end': e.end_date, 'budget': e.budget}
        for e in events
    ]
