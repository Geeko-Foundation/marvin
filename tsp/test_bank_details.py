import io
import time
from datetime import timedelta
from unittest import mock

from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import caches
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from profile.groups import GROUP_REQUESTER
from profile.services.wise_recipient import RETURN_TO_SESSION_KEY
from profile.services.wise_verification import SESSION_KEY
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
        self.assertIn('current_password', self.form(current_password='wrong').errors)
        self.assertTrue(self.form(current_password='right-password-1').is_valid())

    def test_someone_verified_changes_their_account_from_the_profile(self):
        from profile.services.wise_verification import VERIFICATION_STEPS
        caches['limits'].clear()
        self.profile.wise_account_id, self.profile.wise_recipient_verified_at = 111, timezone.now()
        self.profile.save()
        self.client.force_login(self.user)
        link = f'{reverse("signup_banking")}?recreate=1&return_to={reverse("profile")}'
        self.assertContains(self.client.get(reverse('profile')), link.replace('&', '&amp;'))
        self.assertContains(self.client.get(link), 'Your current account stays in use until Wise has confirmed the new one')
        sent = self.client.post(reverse('signup_banking'), {
            'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115',
            'bank_iban': 'DE89370400440532013000', 'current_password': 'right-password-1', 'recreate': '1'})
        # Being verified already must not skip the check of the new account.
        self.assertRedirects(sent, reverse('signup_banking_progress'))
        wise = mock.Mock(sandbox=False)
        wise.create_payee.return_value = {'id': 222}
        wise.get_payee.return_value = {'active': True}
        wise.create_quote.return_value = {'id': 'q1', 'rate': 1}
        wise.create_transfer.return_value = {'id': 7, 'status': 'incoming_payment_waiting'}
        wise.reverse_transfer.return_value = {'status': 'cancelled'}
        with mock.patch('profile.services.wise_verification.get_wise_client', return_value=wise):
            for step, _ in VERIFICATION_STEPS:
                self.profile.refresh_from_db()
                self.assertEqual(self.profile.wise_account_id, 111, f'changed before {step}')
                done = self.client.post(reverse('signup_banking_step'), {'step': step}).json()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.wise_account_id, 222)
        self.assertEqual(done['redirect'], reverse('profile'))
        self.assertEqual(mail.outbox[-1].subject, 'Your payout account was changed')
        self.assertRedirects(self.client.get(reverse('signup_banking_progress')), reverse('signup_complete'))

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
        self.profile.wise_account_id = 111
        self.profile.save()
        self.client.force_login(self.user)
        data = {'banking_method': 'iban', 'banking_currency': 'EUR', 'address_line': '1 Main St', 'city': 'Berlin', 'postal_code': '10115', 
                'bank_iban': 'DE89370400440532013000', 'recreate': '1'}
        for attempt in range(5):
            self.client.post(reverse('signup_banking'), {**data, 'current_password': f'guess-{attempt}'})
        response = self.client.post(reverse('signup_banking'), {**data, 'current_password': 'right-password-1'})
        self.assertContains(response, 'Too many attempts')

    def test_an_account_wise_dropped_still_needs_the_password_to_replace(self):
        self.profile.wise_account_id = 111
        self.profile.banking_method = 'iban'
        self.profile.save()
        from profile.services.wise_recipient import clear_stale_wise_recipient
        clear_stale_wise_recipient(self.profile)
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
