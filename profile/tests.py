from unittest import mock

import requests
from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from profile.decorators import get_profile
from profile.groups import GROUP_PERMISSIONS, GROUP_REQUESTER, user_in_group

PUSH = 'https://updates.push.services.mozilla.com/wpush/v2/'


class GroupSetupTests(TestCase):
    # The test database is built from every migration, so these only run at all
    # if a fresh database can migrate.

    def test_groups_have_their_permissions(self):
        for name, codenames in GROUP_PERMISSIONS.items():
            group = Group.objects.get(name=name)
            self.assertEqual(
                set(group.permissions.values_list('codename', flat=True)),
                set(codenames),
            )


class GetProfileTests(TestCase):

    def test_new_profile_joins_requester_group(self):
        user = User.objects.create_user('newbie', password='x')
        get_profile(user)
        self.assertTrue(user_in_group(user, GROUP_REQUESTER))

    def test_existing_profile_is_reused(self):
        user = User.objects.create_user('again', password='x')
        self.assertEqual(get_profile(user).pk, get_profile(user).pk)


class PushDeliveryTests(TestCase):
    """Alerts reach anyone who subscribed a browser, signed with a key pywebpush can read."""

    def test_the_configured_private_key_loads_and_matches_the_public_key(self):
        import base64

        from cryptography.hazmat.primitives import serialization
        from django.conf import settings
        from py_vapid import Vapid

        keys = settings.WEBPUSH_SETTINGS
        vapid = Vapid.from_string(keys['VAPID_PRIVATE_KEY'])
        public = vapid.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.assertEqual(base64.urlsafe_b64encode(public).decode().rstrip('='), keys['VAPID_PUBLIC_KEY'])

    def test_a_pem_key_is_converted(self):
        from marvin.settings import _DEV_VAPID_PRIVATE_KEY
        from marvin.utils import normalize_vapid_private_key
        converted = normalize_vapid_private_key(_DEV_VAPID_PRIVATE_KEY.replace('\n', '\\n'))
        self.assertNotIn('BEGIN', converted)
        self.assertEqual(normalize_vapid_private_key(converted), converted)

    def subscribe(self, user, endpoint):
        """A browser with real keys, so the real library can encrypt for it."""
        import base64

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from webpush.models import PushInformation, SubscriptionInfo

        point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        subscription = SubscriptionInfo.objects.create(
            browser='firefox', endpoint=endpoint, p256dh=base64.urlsafe_b64encode(point).decode(),
            auth=base64.urlsafe_b64encode(bytes(16)).decode())
        return PushInformation.objects.create(user=user, subscription=subscription)

    def alert(self, user, *answers):
        """Send an alert with only the network faked, and return the addresses Marvin called."""
        from profile.services.push_notifications import PUSH_TIMEOUT, send_push_to_user

        with mock.patch('requests.post', side_effect=answers or None, return_value=mock.Mock(status_code=201)) as post:
            send_push_to_user(user, head='Hi', body='There')
        self.assertTrue(all(call.kwargs['timeout'] == PUSH_TIMEOUT for call in post.call_args_list))
        return [call.args[0] for call in post.call_args_list]

    def test_a_subscribed_user_is_sent_an_alert(self):
        user = User.objects.create_user('pushee', password='x')
        self.assertEqual(self.alert(user), [])
        self.subscribe(user, PUSH + '1')
        self.assertEqual(self.alert(user), [PUSH + '1'])

    def test_a_failing_browser_does_not_stop_the_others_and_a_gone_one_is_forgotten(self):
        user = User.objects.create_user('pushee', password='x')
        for name in ('third', 'second', 'first'):  # the newest is sent to first
            self.subscribe(user, PUSH + name)
        gone = mock.Mock(status_code=410, reason='Gone', text='')
        with self.assertLogs('marvin.webpush', 'ERROR'):
            called = self.alert(user, gone, requests.ConnectionError(), mock.Mock(status_code=201))
        self.assertEqual(called, [PUSH + 'first', PUSH + 'second', PUSH + 'third'])
        self.assertEqual(self.alert(user), [PUSH + 'second', PUSH + 'third'])

    def test_a_long_list_of_browsers_cannot_hold_up_a_page(self):
        from profile.services.push_notifications import MAX_BROWSERS

        user = User.objects.create_user('pushee', password='x')
        for number in range(MAX_BROWSERS + 1):
            self.subscribe(user, PUSH + str(number))
        self.assertEqual(len(self.alert(user)), MAX_BROWSERS)

    def test_alerts_only_go_to_a_real_push_service(self):
        user = User.objects.create_user('pushee', password='x')
        for endpoint in (
            'https://evil.example/push', 'https://127.0.0.1/push', 'http://fcm.googleapis.com/push',
            'https://fcm.googleapis.com.evil.example/push', 'https://fcm.googleapis.com@evil.example/push',
            'https://evil.example\\@fcm.googleapis.com/push', 'https://evil.example/?.notify.windows.com/',
        ):
            self.subscribe(user, endpoint)
        self.assertEqual(self.alert(user), [])

    def test_a_browser_can_only_subscribe_at_a_real_push_service(self):
        from tsp.tests import make_requester

        user = make_requester('pushee')
        old = self.subscribe(user, 'https://evil.example/push').subscription

        def save(status_type, endpoint, keys=None):
            data = {'status_type': status_type, 'browser': 'firefox', 'user_agent': '',
                    'subscription': {'endpoint': endpoint, 'keys': keys or {'auth': 'a', 'p256dh': 'p'}}}
            return self.client.post(reverse('save_webpush_info'), data, content_type='application/json').status_code

        self.assertEqual(save('subscribe', PUSH), 302)  # to the login page
        self.client.force_login(user)
        for endpoint in (
            PUSH, 'https://fcm.googleapis.com/fcm/send/1', 'https://web.push.apple.com/1',
            'https://wns2-par02p.notify.windows.com/w/?token=1',
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(save('subscribe', endpoint), 201)
        self.assertEqual(save('subscribe', 'https://evil.example/new'), 400)
        self.assertEqual(self.client.post(reverse('save_webpush_info'), [], content_type='application/json').status_code, 400)
        # One saved before this rule can still be turned off.
        self.assertEqual(save('unsubscribe', old.endpoint, {'auth': old.auth, 'p256dh': old.p256dh}), 202)
        self.assertFalse(user.webpush_info.filter(subscription__endpoint__contains='evil.example').exists())

    def test_the_profile_and_dashboard_offer_one_button(self):
        from django.conf import settings

        from tsp.tests import make_requester

        self.client.force_login(make_requester('alertsviewer'))
        key = settings.WEBPUSH_SETTINGS['VAPID_PUBLIC_KEY']
        for name in ('profile', 'dashboard'):
            with self.subTest(page=name):
                html = self.client.get(reverse(name)).content.decode()
                self.assertIn('data-alerts-toggle', html)
                self.assertIn(f'data-vapid-key="{key}"', html)
                self.assertNotIn('webpush.js', html)
