"""Booking.com hotel search through AnyAPI (https://getanyapi.com/docs/api-reference/booking/search)."""
from urllib.parse import urlencode

import requests
from django.conf import settings

SEARCH_URL = 'https://api.getanyapi.com/v1/run/booking.search'


class SearchError(Exception):
    pass


def search(*, city, check_in, check_out, adults, currency='EUR', limit=10):
    """Hotels as AnyAPI returns them: name, url, stars, price (whole stay), pricePerNight, currency and so on."""
    if not settings.ANYAPI_API_KEY:
        raise SearchError('Set ANYAPI_API_KEY to search for hotels.')
    try:
        response = requests.post(
            SEARCH_URL,
            headers={'Authorization': f'Bearer {settings.ANYAPI_API_KEY}'},
            json={'query': city, 'checkIn': check_in.isoformat(), 'checkOut': check_out.isoformat(),
                  'adults': adults, 'currency': currency, 'limit': limit},
            timeout=60,
        )
        response.raise_for_status()
        output = response.json()['output']
        hotels = output['data']['items'] if output['found'] else []
        # The links come back bare, so the hotel page would open without the dates searched for.
        stay = urlencode({'checkin': check_in, 'checkout': check_out, 'group_adults': adults, 'no_rooms': 1,
                          'selected_currency': currency})
        for hotel in hotels:
            if hotel.get('url'):
                hotel['url'] += ('&' if '?' in hotel['url'] else '?') + stay
        return hotels
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SearchError('The hotel search failed. Try again later.') from exc
