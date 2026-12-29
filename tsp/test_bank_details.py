import io
import re
import time
from datetime import timedelta
from unittest import mock

import requests
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import caches
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from profile.audit_log import AuditLogEntry
from profile.groups import GROUP_FINANCE, GROUP_REQUESTER
from profile.services.wise_recipient import RETURN_TO_SESSION_KEY, clear_wise_recipient
from profile.services.wise_verification import SESSION_KEY, VERIFICATION_STEPS
from tsp.tests import make_user


class BankingRedirectTests(TestCase):
    """Finishing banking setup only ever leads back into the site."""

    def setUp(self):
        self.client.force_login(make_user('returner', [GROUP_REQUESTER]))

    def stored_after(self, return_to):
        self.client.get(reverse('signup_banking'), {'return_to': return_to})
        return self.client.session.get(RETURN_TO_SESSION_KEY)

    def test_a_link_elsewhere_or_a_script_is_not_kept(self):
        self.assertIsNone(self.stored_after('javascript:alert(document.cookie)'))
        self.assertIsNone(self.stored_after('https://evil.example/login'))

    def test_a_page_on_this_site_is_kept(self):
        self.assertEqual(self.stored_after('/requests/new/'), '/requests/new/')


class BankingSessionTests(TestCase):
    """Bank details typed in for checking do not stay in the session."""

    def setUp(self):
        self.client.force_login(make_user('sessionowner', [GROUP_REQUESTER], onboarded=False))

    def seed(self, started_at):
        session = self.client.session
        session[SESSION_KEY] = {'banking': {'bank_iban': 'DE89370400440532013000'}, 'started_at': started_at}
        session.save()

    def test_opening_the_banking_form_again_drops_an_abandoned_attempt(self):
        self.seed(time.time())
        self.client.get(reverse('signup_banking'))
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_an_attempt_older_than_an_hour_is_dropped(self):
        self.seed(0)
        self.client.post(reverse('signup_banking_step'), {'step': 'create_payee'})
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_an_old_attempt_is_dropped_on_any_page(self):
        self.seed(0)
        self.client.get(reverse('dashboard'))
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_an_old_attempt_is_dropped_even_if_they_never_come_back(self):
        self.seed(0)
        session = Session.objects.get()
        expires = session.expire_date
        call_command('clean_sessions', stdout=io.StringIO())
        session.refresh_from_db()
        self.assertNotIn(SESSION_KEY, session.get_decoded())
        self.assertIn('_auth_user_id', session.get_decoded())  # still signed in, for as long as before
        self.assertEqual(session.expire_date, expires)

    def test_a_check_still_running_is_left_alone_and_an_ended_session_goes(self):
        self.seed(time.time())
        call_command('clean_sessions', stdout=io.StringIO())
        self.assertIn(SESSION_KEY, Session.objects.get().get_decoded())
        Session.objects.update(expire_date=timezone.now() - timedelta(seconds=1))
        call_command('clean_sessions', stdout=io.StringIO())
        self.assertFalse(Session.objects.exists())

    def test_a_failed_step_drops_the_bank_details(self):
        from profile.services.wise_verification import WiseVerificationError
        self.seed(time.time())
        with mock.patch('tsp.views.run_verification_step',
                        side_effect=WiseVerificationError('create_payee', 'Invalid IBAN')):
            response = self.client.post(reverse('signup_banking_step'), {'step': 'create_payee'})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(SESSION_KEY, self.client.session)


class BankCheckErrorTests(TestCase):
    """What went wrong inside Marvin is for the log, not for the person setting up their account."""

    def shown(self, **patch):
        self.client.force_login(make_user('newcomer', [GROUP_REQUESTER], onboarded=False))
        session = self.client.session
        session[SESSION_KEY] = {'account_id': 5, 'steps_done': ['create_payee', 'add_bank_details'], 'started_at': time.time(),
                                'banking': {'banking_method': 'iban', 'banking_currency': 'EUR', 'bank_iban': 'DE89370400440532013000'}}
        session.save()
        with mock.patch(**patch):
            response = self.client.post(reverse('signup_banking_step'), {'step': 'create_quote'})
        self.assertEqual(response.status_code, 422)
        return response.json()['message']

    def test_an_unreachable_wise_does_not_show_our_profile_number(self):
        error = requests.ConnectionError("HTTPSConnectionPool(host='api.wise.com'): Max retries exceeded with url: /v3/profiles/123/quotes")
        with override_settings(WISE_API_TOKEN='t', WISE_API_PROFILE_ID='123'):
            message = self.shown(target='requests.Session.request', side_effect=error)
        self.assertEqual(message, 'Could not reach Wise. Try again in a few minutes.')

    def test_an_error_of_our_own_is_not_shown_either(self):
        message = self.shown(target='profile.services.wise_verification.get_wise_client',
                             return_value=mock.Mock(create_quote=mock.Mock(side_effect=KeyError('secret_name'))))
        self.assertIn('Something went wrong on our side', message)
        self.assertNotIn('secret_name', message)


class LiveBankCheckTests(TestCase):

    def test_the_bank_check_creates_and_cancels_a_transfer_but_never_funds_it(self):
        # Funding needs an approval in Wise, which left a paused 0.01 transfer
        # for every check. Creating the transfer is what proves the account.
        from profile.services.wise_verification import VERIFICATION_STEPS, run_verification_step
        self.assertNotIn('fund_transfer', [step for step, _ in VERIFICATION_STEPS])
        for sandbox in (False, True):
            with self.subTest(sandbox=sandbox):
                profile = make_user(f'payee{int(sandbox)}', [GROUP_REQUESTER]).profile
                state = {'account_id': 5, 'banking': {'banking_method': 'iban', 'bank_iban': 'DE89370400440532013000'}}
                client = mock.Mock(sandbox=sandbox)
                client.create_quote.return_value = {'id': 'q1', 'rate': 1}
                client.create_transfer.return_value = {'id': 7, 'status': 'incoming_payment_waiting'}
                client.reverse_transfer.return_value = {'status': 'cancelled'}
                with mock.patch('profile.services.wise_verification.get_wise_client', return_value=client):
                    for step in ('create_quote', 'create_test_transfer', 'reverse_transfer'):
                        run_verification_step(profile, state, step)
                client.create_transfer.assert_called_once()
                client.fund_or_advance_transfer.assert_not_called()
                client.fund_transfer.assert_not_called()
                client.reverse_transfer.assert_called_once_with(7)
                self.assertEqual(client.create_transfer.call_args.kwargs['reference'], 'VERIFY')

    def test_bank_setup_stops_after_a_few_tries_a_day(self):
        caches['limits'].clear()
        user = make_user('retrier', [GROUP_REQUESTER], onboarded=False)
        profile = user.profile
        profile.country = 'DE'
        profile.save()
        self.client.force_login(user)
        data = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115', 'bank_iban': 'DE89370400440532013000'}
        for _ in range(5):
            self.client.post(reverse('signup_banking'), data)
        response = self.client.post(reverse('signup_banking'), data)
        self.assertContains(response, 'Too many attempts to set up bank details today.')


class PayoutChangeTests(TestCase):

    def setUp(self):
        self.user = make_user('traveller', [GROUP_REQUESTER])
        self.user.set_password('right-password-1')
        self.user.save()
        self.profile = self.user.profile
        self.device = TOTPDevice.objects.create(user=self.user, name='app', confirmed=True)

    def code(self):
        """What the app shows now. A code works once, so the device forgets that it saw one."""
        TOTPDevice.objects.filter(pk=self.device.pk).update(last_t=-1, throttling_failure_count=0, throttling_failure_timestamp=None)
        return str(totp(self.device.bin_key)).zfill(6)

    def form(self, **extra):
        from profile.forms import WiseRecipientForm
        data = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115', 
                'bank_iban': 'DE89370400440532013000', **extra}
        return WiseRecipientForm(data, profile=self.profile)

    def test_first_setup_needs_no_password(self):
        self.profile.wise_account_id = None
        self.assertTrue(self.form().is_valid())

    def test_changing_an_existing_account_needs_the_password(self):
        self.profile.wise_account_id = 111
        self.assertIn('current_password', self.form().errors)
        self.assertIn('current_password', self.form(current_password='wrong', otp_code=self.code()).errors)
        self.assertTrue(self.form(current_password='right-password-1', otp_code=self.code()).is_valid())

    def test_changing_an_existing_account_needs_a_fresh_code_too(self):
        self.profile.wise_account_id = 111
        right = {'current_password': 'right-password-1'}
        self.assertEqual(self.form(**right).errors['otp_code'], ['Enter the code from your authenticator app.'])
        self.assertTrue(self.form(**right, otp_code=str(totp(self.device.bin_key)).zfill(6)).is_valid())   # an empty one is no wrong try
        self.assertIn('otp_code', self.form(**right, otp_code='000000').errors)
        code = self.code()
        # A mistake elsewhere does not use the code up, but a second change needs a new one.
        self.assertNotIn('otp_code', self.form(**right, otp_code=code, bank_iban='').errors)
        self.assertTrue(self.form(**right, otp_code=f'{code[:3]} {code[3:]}').is_valid())
        self.assertIn('otp_code', self.form(**right, otp_code=code).errors)
        self.device.delete()
        self.assertEqual(self.form(**right, otp_code=code).errors['otp_code'], ['Set up your authenticator app first.'])

    def test_a_new_account_is_logged_and_emailed(self):
        from unittest import mock

        from profile.models import AuditLogEntry
        from profile.services.wise_verification import run_verification_step
        self.profile.wise_account_id = 111
        self.profile.save()
        state = {'account_id': 222, 'banking': {'banking_method': 'iban', 'bank_iban': 'DE89370400440532013000'}}
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=mock.Mock()):
            run_verification_step(self.profile, state, 'finalize')
        entry = AuditLogEntry.objects.get(action='profile.payout_account_changed')
        self.assertIn('111 -> 222', entry.detail)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])

    def test_wrong_passwords_use_up_the_days_attempts(self):
        from django.core.cache import caches
        caches['limits'].clear()
        self.profile.banking_method = 'iban'
        clear_wise_recipient(self.profile)
        self.profile.save()
        self.client.force_login(self.user)
        data = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115', 
                'bank_iban': 'DE89370400440532013000', 'recreate': '1'}
        for attempt in range(5):
            response = self.client.post(reverse('signup_banking'), {**data, 'current_password': f'guess-{attempt}'})
            self.assertContains(response, 'Enter your current password')
        # From now on a right password looks exactly like a wrong one, with or without a code.
        for extra in ({'current_password': 'right-password-1', 'otp_code': self.code()}, {'current_password': 'right-password-1'},
                      {'current_password': 'guess-6'}):
            response = self.client.post(reverse('signup_banking'), {**data, **extra})
            self.assertContains(response, 'Too many attempts')
            self.assertEqual(response.context['form'].errors, {})

    def test_an_account_wise_dropped_still_needs_the_password_to_replace(self):
        self.profile.wise_account_id = 111
        self.profile.banking_method = 'iban'
        self.profile.save()
        clear_wise_recipient(self.profile)
        self.assertIsNone(self.profile.wise_account_id)
        self.assertIn('current_password', self.form().errors)

    def test_replacing_a_dropped_account_is_logged_and_emailed(self):
        from unittest import mock

        from profile.models import AuditLogEntry
        from profile.services.wise_verification import run_verification_step
        self.profile.wise_account_id = None
        self.profile.banking_method = 'iban'
        self.profile.save()
        state = {'account_id': 222, 'banking': {'banking_method': 'iban', 'bank_iban': 'DE89370400440532013000'}}
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=mock.Mock()):
            run_verification_step(self.profile, state, 'finalize')
        entry = AuditLogEntry.objects.get(action='profile.payout_account_changed')
        self.assertIn('(cleared) -> 222', entry.detail)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])


class PayoutChangeRequestTests(TestCase):
    """Someone who is paid to a working account cannot swap it alone: finance deletes the old one first."""

    code = PayoutChangeTests.code

    def setUp(self):
        PayoutChangeTests.setUp(self)
        caches['limits'].clear()
        self.finance = make_user('finance1', [GROUP_FINANCE])
        self.profile.wise_account_id, self.profile.wise_recipient_verified_at = 111, timezone.now()
        self.profile.banking_method = 'iban'
        self.profile.save()
        self.decide_url = reverse('payout_change_decide', args=[self.user.pk])
        mail.outbox = []

    def link(self):
        """Press the button, and return the link that arrives in the inbox."""
        self.client.force_login(self.user)
        self.assertContains(self.client.post(reverse('payout_change_request'), follow=True), 'We have emailed')
        self.assertEqual(mail.outbox[-1].to, [self.user.email])
        self.assertIn('Someone, probably you', mail.outbox[-1].body)
        return re.search(r'http://testserver(/\S+)', mail.outbox[-1].body)[1]

    def ask(self):
        return self.client.get(self.link(), follow=True)

    def decide(self, decision, user=None):
        self.client.force_login(user or self.finance)
        return self.client.post(self.decide_url, {'decision': decision}, follow=True)

    def account(self):
        self.profile.refresh_from_db()
        return self.profile.wise_account_id

    def test_the_whole_way(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('profile')), 'Change bank details')
        # Not even with the address of the form.
        for data in ({'recreate': '1'}, {'recreate': '1', 'return_to': '/profile/'}):
            self.assertRedirects(self.client.get(reverse('signup_banking'), data), reverse('signup_complete'))

        # Finance hears nothing until the owner has opened the link in their inbox.
        link = self.link()
        self.assertEqual(len(mail.outbox), 1)
        self.account()
        self.assertIsNone(self.profile.payout_change_requested_at)
        self.assertContains(self.client.get(link, follow=True), 'You asked finance on')
        self.assertEqual([m.to for m in mail.outbox], [[self.user.email], [self.finance.email]])
        self.client.get(link)
        self.client.post(reverse('payout_change_request'))
        self.assertEqual((len(mail.outbox), self.account()), (2, 111))   # asked once, and still paid as before

        self.client.force_login(self.finance)
        dashboard = self.client.get(reverse('dashboard'))
        self.assertContains(dashboard, self.user.email)
        # In a hidden field: the confirm dialog sends the form without the button that was pressed.
        self.assertContains(dashboard, '<input type="hidden" name="decision" value="delete">', html=True)
        self.assertNotContains(self.decide('delete'), self.user.email)
        self.assertIsNone(self.account())
        self.assertIsNone(self.profile.payout_change_requested_at)
        entry = AuditLogEntry.objects.get(action='profile.payout_account_cleared')
        self.assertEqual((entry.user, entry.detail), (self.finance, 'Wise recipient 111 deleted on request'))
        self.assertEqual(mail.outbox[-1].to, [self.user.email])
        self.assertIn(reverse('signup_banking'), mail.outbox[-1].body)

        self.client.force_login(self.user)
        new = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115',
               'bank_iban': 'DE89370400440532013000', 'current_password': 'right-password-1'}
        self.assertContains(self.client.post(reverse('signup_banking'), new), 'Enter the code from your authenticator app')
        self.assertRedirects(self.client.post(reverse('signup_banking'), {**new, 'otp_code': self.code()}), reverse('signup_banking_progress'))
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=self.wise()):
            for step, _ in VERIFICATION_STEPS:
                self.assertEqual(self.client.post(reverse('signup_banking_step'), {'step': step}).status_code, 200, step)
        self.assertEqual(self.account(), 222)

    def wise(self):
        wise = mock.Mock(sandbox=False)
        wise.create_payee.return_value = {'id': 222}
        wise.get_payee.return_value = {'active': True}
        wise.create_quote.return_value = {'id': 'q1', 'rate': 1}
        wise.create_transfer.return_value = {'id': 7, 'status': 'incoming_payment_waiting'}
        wise.reverse_transfer.return_value = {'status': 'cancelled'}
        return wise

    def test_the_link_works_only_for_its_owner_and_for_a_day(self):
        link = self.link()
        self.client.logout()
        self.assertIn('login', self.client.get(link).headers['Location'])
        self.client.force_login(make_user('stranger', [GROUP_REQUESTER]))
        self.assertContains(self.client.get(link, follow=True), 'expired or was already used')
        self.client.force_login(self.user)
        with mock.patch('django.core.signing.time.time', return_value=time.time() + 25 * 60 * 60):
            self.assertContains(self.client.get(link, follow=True), 'expired or was already used')
        self.account()
        self.assertIsNone(self.profile.payout_change_requested_at)
        # Nor for an account that has been replaced since.
        self.profile.wise_account_id = 333
        self.profile.save()
        self.assertContains(self.client.get(link, follow=True), 'expired or was already used')

    def test_the_emails_stop_after_a_few_a_day(self):
        for _ in range(5):
            self.link()
        self.assertContains(self.client.post(reverse('payout_change_request'), follow=True), 'We could not send the email')
        self.assertEqual(len(mail.outbox), 5)

    def test_finance_can_keep_the_account(self):
        self.ask()
        self.decide('keep')
        self.assertEqual((self.account(), self.profile.payout_change_requested_at), (111, None))
        self.assertIn('kept your bank details', mail.outbox[-1].body)
        self.assertContains(self.decide('delete'), 'dealt with already')
        self.assertEqual(self.account(), 111)

    def test_only_finance_decides_and_never_about_themselves(self):
        self.ask()
        self.assertEqual(self.client.post(self.decide_url, {'decision': 'delete'}).status_code, 403)
        self.user.groups.add(self.finance.groups.get())
        self.assertContains(self.decide('delete', user=self.user), 'Someone else in finance')
        self.assertEqual(self.account(), 111)

    def test_a_check_left_open_elsewhere_cannot_replace_a_working_account(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[SESSION_KEY] = {'account_id': 222, 'steps_done': [s for s, _ in VERIFICATION_STEPS[:-1]], 'started_at': time.time(),
                                'banking': {'banking_method': 'iban', 'bank_iban': 'DE89370400440532013000'}}
        session.save()
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=self.wise()):
            self.assertEqual(self.client.post(reverse('signup_banking_step'), {'step': 'finalize'}).status_code, 400)
        self.assertEqual(self.account(), 111)
