"""What the funds app asks the travel programme before it closes an event's account."""

from django.utils.text import slugify

from payments.models import PaymentRecord
from tsp.models import RequestState, SETTLED_PAYMENT_STATUSES, TravelRequest

def account_name(event, currency: str) -> str:
    """``DE-EUR: opensuse-conference``: country, currency, then the event's name as a slug.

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
