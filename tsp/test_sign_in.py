import re
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache, caches
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from profile.groups import GROUP_FINANCE, GROUP_REQUESTER
from tsp.tests import make_requester, make_user
from tsp.views import _safe_next


def link_in(message):
    return re.search(r'https?://testserver(/\S+)', message.body).group(1)


PASSWORD = 'a-Long-pass-phrase-9'


class LoginLimitTests(TestCase):
    """Guessing passwords for one account stops after ten wrong tries."""

    def setUp(self):
        from django.core.cache import caches
        caches['limits'].clear()
        self.user = make_user('lockme', [GROUP_REQUESTER])

        self.user.set_password('right-pass-phrase-9')
        self.user.save()

    def attempt(self, password, **extra):
        return self.client.post(reverse('login'), {'username': 'lockme', 'password': password, **extra})

    def test_the_account_locks_after_ten_failures_even_for_the_right_password(self):
        for _ in range(10):
            self.attempt('wrong')
        response = self.attempt('right-pass-phrase-9')
        self.assertContains(response, 'Too many failed sign-in attempts')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_signing_in_clears_earlier_failures(self):
        for _ in range(9):
            self.attempt('wrong')
        self.assertEqual(self.attempt('right-pass-phrase-9').status_code, 302)
        self.client.logout()
        for _ in range(9):
            self.attempt('wrong')
        self.assertEqual(self.attempt('right-pass-phrase-9').status_code, 302)

    def test_a_spread_out_attack_leaves_each_address_one_try_and_the_owner_still_gets_in(self):
        from tsp.views import LOGIN_ACCOUNT_FAILURE_LIMIT, LOGIN_LOCK_SECONDS, _count_one
        for _ in range(LOGIN_ACCOUNT_FAILURE_LIMIT):
            _count_one('login-failures:lockme', LOGIN_LOCK_SECONDS)

        def attempt_from(address, password):
            return self.client.post(reverse('login'), {'username': 'lockme', 'password': password},
                                    REMOTE_ADDR=address)
        attempt_from('10.0.0.2', 'wrong')
        self.assertContains(attempt_from('10.0.0.2', 'right-pass-phrase-9'), 'Too many failed sign-in attempts')
        self.assertEqual(attempt_from('10.0.0.3', 'right-pass-phrase-9').status_code, 302)

    def test_limits_hold_in_the_database_cache_production_uses(self):
        from unittest import mock

        from django.core.cache import caches
        from django.core.management import call_command
        from django.test import override_settings

        from tsp import views
        database = {'BACKEND': 'django.core.cache.backends.db.DatabaseCache', 'LOCATION': 'test_limits',
                    'TIMEOUT': 24 * 60 * 60}
        with override_settings(CACHES={'default': database, 'limits': database}):
            call_command('createcachetable', verbosity=0)
            with mock.patch.object(views, 'limits', caches['limits']):
                results = [views._under_limit('bank-setup:1', 5, 24 * 60 * 60) for _ in range(6)]
        self.assertEqual(results, [True] * 5 + [False])

    def test_next_never_leads_off_the_site(self):
        response = self.attempt('right-pass-phrase-9', next='https://evil.example/phish')
        self.assertEqual(response['Location'], reverse('dashboard'))
        self.client.logout()
        response = self.attempt('right-pass-phrase-9', next='/events/')
        self.assertEqual(response['Location'], '/events/')


class LoginLockoutTests(TestCase):
    """Guessing from one place does not lock the owner out everywhere."""

    def setUp(self):
        cache.clear()
        self.user = make_user('lockowner', [GROUP_REQUESTER])
        self.user.set_password('right-pass-phrase-9')
        self.user.save()

    def attempt(self, password, address):
        return self.client.post(reverse('login'), {'username': 'lockowner', 'password': password},
                                REMOTE_ADDR=address)

    def test_the_owner_signs_in_from_elsewhere_while_a_guesser_is_locked(self):
        for _ in range(10):
            self.attempt('wrong', '203.0.113.9')
        self.assertContains(self.attempt('right-pass-phrase-9', '203.0.113.9'), 'Too many failed')
        self.assertEqual(self.attempt('right-pass-phrase-9', '198.51.100.4').status_code, 302)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SignInLimitTests(TestCase):

    def setUp(self):
        caches['limits'].clear()
        self.user = make_user('target', [GROUP_REQUESTER])
        self.user.set_password(PASSWORD)
        self.user.save()

    # Counts live in 15-minute windows; a fixed clock stops the run crossing one and resetting them.
    @mock.patch('tsp.views.time.time', return_value=1_800_000_000)
    def test_made_up_names_cannot_push_a_lock_out(self, _clock):
        for _ in range(10):
            self.client.post(reverse('login'), {'username': 'target', 'password': 'wrong'})
        # More than the default cache holds, which used to flush the count.
        for i in range(400):
            self.client.post(reverse('login'), {'username': f'nobody{i}', 'password': 'x'})
        response = self.client.post(reverse('login'), {'username': 'target', 'password': PASSWORD})
        self.assertContains(response, 'Too many failed sign-in attempts')

    def test_the_admin_signs_in_through_the_same_page(self):
        response = self.client.get('/admin/login/?next=/admin/')
        self.assertRedirects(response, reverse('login') + '?next=/admin/', fetch_redirect_response=False)


class SignInMessageTests(TestCase):
    def test_a_wrong_sign_in_talks_about_email_not_username(self):
        page = self.client.post(reverse('login'), {'username': 'nobody@example.org', 'password': 'x'})
        self.assertContains(page, 'That email and password do not match an account.')


class PasswordResetTests(TestCase):
    """Someone who forgets their password can get back in without an admin."""

    def test_the_whole_reset_works_from_the_emailed_link(self):
        user = make_user('forgetful', [GROUP_REQUESTER])
        self.assertContains(self.client.get(reverse('login')), reverse('password_reset'))
        self.client.post(reverse('password_reset'), {'email': user.email})
        self.assertEqual(len(mail.outbox), 1)
        link = next(line for line in mail.outbox[0].body.splitlines() if '/password/reset/' in line)
        path = link.split('testserver', 1)[1]
        form_page = self.client.get(path, follow=True)
        self.assertContains(form_page, 'Choose a new password')
        self.client.post(form_page.redirect_chain[-1][0], {
            'new_password1': 'a-Fresh-pass-phrase-7', 'new_password2': 'a-Fresh-pass-phrase-7'})
        user.refresh_from_db()
        self.assertTrue(user.check_password('a-Fresh-pass-phrase-7'))

    def test_an_unknown_address_says_the_same_and_sends_nothing(self):
        response = self.client.post(reverse('password_reset'), {'email': 'nobody@example.org'}, follow=True)
        self.assertContains(response, 'Check your email')
        self.assertEqual(len(mail.outbox), 0)


class AccountTests(TestCase):

    def setUp(self):
        caches['limits'].clear()

    def sign_up(self, email='newcomer@example.org', password=PASSWORD):
        return self.client.post(reverse('signup'), {
            'email': email, 'first_name': 'New', 'last_name': 'Comer',
            'password1': password, 'password2': password, 'accept_terms': 'on',
        })

    def test_a_switched_off_account_cannot_switch_itself_back_on(self):
        user = make_user('leaver', [GROUP_FINANCE])
        self.client.force_login(user)
        self.client.logout()
        User.objects.filter(pk=user.pk).update(is_active=False)

        self.client.post(reverse('signup_resend'), {'email': user.email})
        self.assertEqual(len(mail.outbox), 0)

    def test_the_link_confirms_the_address_without_signing_in(self):
        self.sign_up()
        response = self.client.get(link_in(mail.outbox[0]))
        self.assertRedirects(response, reverse('login'), fetch_redirect_response=False)
        self.assertTrue(User.objects.get(username='newcomer@example.org').is_active)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_sign_up_refuses_a_weak_password(self):
        response = self.sign_up(password='a')
        self.assertContains(response, 'This password is too short.')
        self.assertFalse(User.objects.filter(username='newcomer@example.org').exists())

    def test_the_link_can_be_sent_again_only_a_few_times_a_day(self):
        self.sign_up()
        for _ in range(5):
            self.client.post(reverse('signup_resend'), {'email': 'newcomer@example.org'})
        self.assertEqual(len(mail.outbox), 1 + 3)


class EmailFloodTests(TestCase):
    def test_password_links_to_one_address_are_limited(self):
        from tsp.views import RESEND_LIMIT, limits
        limits.clear()
        user = make_requester('floodowner')
        user.email = 'flood@example.org'
        user.save()
        for _ in range(RESEND_LIMIT + 3):
            self.client.post(reverse('password_reset'), {'email': user.email})
        self.assertEqual(len(mail.outbox), RESEND_LIMIT)

    def test_a_plain_link_does_not_sign_anyone_out(self):
        self.client.force_login(make_requester('linkowner'))
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        self.assertIn('_auth_user_id', self.client.session)


class SafeNextTests(SimpleTestCase):
    """Every page that sends people on to an address from the request asks this first."""

    def test_only_addresses_on_this_site_are_followed(self):
        request = RequestFactory().get('/')
        for url in ('/reports/?status=paid', 'http://testserver/profile/'):
            self.assertEqual(_safe_next(request, url, '/home/'), url)
        for url in (None, '', 'https://evil.example/x', '//evil.example/x', '///evil.example', '/\\evil.example', 'http:evil.example',
                    'https:/evil.example', ' https://evil.example', '\thttps://evil.example', 'javascript:alert(1)',
                    'http://testserver@evil.example/', 'http://testserver.evil.example/'):
            with self.subTest(url=url):
                self.assertEqual(_safe_next(request, url, '/home/'), '/home/')
