"""Confirming that an email address belongs to the person using it."""

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import signing
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from marvin.mail import send_email


class ActivationTokenGenerator(PasswordResetTokenGenerator):
    """
    A link that works once: it is tied to the account still being inactive.

    The separate salt keeps these links from ever working as password reset
    links, and the other way round.
    """

    key_salt = 'marvin.accounts.ActivationTokenGenerator'

    def _make_hash_value(self, user, timestamp):
        return f'{user.pk}{user.is_active}{user.password}{timestamp}'


activation_token = ActivationTokenGenerator()


def send_activation_email(request, user):
    """Email ``user`` the link that switches their account on."""
    link = request.build_absolute_uri(reverse('signup_activate', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
        'token': activation_token.make_token(user),
    }))
    return send_email(user.email, f'Confirm your email address for {settings.BRAND_APP_NAME}',
                      'email/activate_account.txt', {'user': user, 'link': link})


EMAIL_CHANGE_SALT = 'marvin.accounts.email_change'
EMAIL_CHANGE_MAX_AGE = 3 * 24 * 60 * 60


def send_email_change_link(request, user, new_email):
    """
    Email ``new_email`` a link that moves the account over to it.

    The link names the old address too, so it stops working once the change
    has been made or the address has changed some other way.
    """
    token = signing.dumps({'user': user.pk, 'from': user.email, 'to': new_email}, salt=EMAIL_CHANGE_SALT)
    link = request.build_absolute_uri(reverse('email_change_confirm', kwargs={'token': token}))
    return send_email(new_email, f'Confirm your new email address for {settings.BRAND_APP_NAME}',
                      'email/confirm_email_change.txt', {'user': user, 'link': link})


def read_email_change_link(token):
    """Return ``(user_pk, old_email, new_email)`` from a link, or ``None`` if it is bad or old."""
    try:
        data = signing.loads(token, salt=EMAIL_CHANGE_SALT, max_age=EMAIL_CHANGE_MAX_AGE)
    except signing.BadSignature:
        return None
    return data['user'], data['from'], data['to']


PAYOUT_CHANGE_SALT = 'marvin.accounts.payout_change'
PAYOUT_CHANGE_MAX_AGE = 24 * 60 * 60


def send_payout_change_link(request, profile):
    """Ask the owner, in their inbox, whether it was them who wants to be paid to another account."""
    token = signing.dumps([profile.user_id, profile.wise_account_id], salt=PAYOUT_CHANGE_SALT)
    link = request.build_absolute_uri(reverse('payout_change_confirm', kwargs={'token': token}))
    return send_email(profile.user.email, 'Confirm that you want to change your bank details',
                      'email/confirm_payout_change.txt', {'user': profile.user, 'link': link})


def is_payout_change_link(token, profile) -> bool:
    """True for a link sent to this person in the last day, about the account they still have."""
    try:
        return signing.loads(token, salt=PAYOUT_CHANGE_SALT, max_age=PAYOUT_CHANGE_MAX_AGE) == [profile.user_id, profile.wise_account_id]
    except signing.BadSignature:
        return False
