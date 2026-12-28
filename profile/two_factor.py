"""Two-step sign-in with an authenticator app, through django-otp."""

from django.conf import settings
from django.shortcuts import redirect
from django.urls import Resolver404, resolve
from django.utils.http import urlencode
from django_otp import devices_for_user

# Pages someone part way through signing in can still reach.
EXEMPT_URL_NAMES = {'two_factor_setup', 'two_factor_verify', 'logout', 'service_status'}


def has_authenticator(user):
    return any(devices_for_user(user, confirmed=True))


class TwoFactorMiddleware:
    """
    Hold every signed-in user at the code prompt until they pass it.

    Requesters too: they receive money.

    Runs after django-otp's middleware, which tells it whether this session
    has already been verified with a code.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (settings.TWO_FACTOR_ENFORCED and user.is_authenticated
                and not user.is_verified() and not self._exempt(request)):
            response = redirect('two_factor_verify' if has_authenticator(user) else 'two_factor_setup')
            response['Location'] += '?' + urlencode({'next': request.get_full_path()})
            return response
        return self.get_response(request)

    @staticmethod
    def _exempt(request):
        if request.path_info.startswith(('/static/', '/admin/logout/')):
            return True
        try:
            return resolve(request.path_info).url_name in EXEMPT_URL_NAMES
        except Resolver404:
            return False
