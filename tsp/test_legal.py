from django.test import TestCase
from django.urls import reverse

from tsp.tests import make_requester


class LegalPageTests(TestCase):
    def test_anyone_can_read_both_documents_without_signing_in(self):
        for name, heading in (('terms', 'Terms and Conditions'), ('privacy', 'Privacy')):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, heading)
            self.assertContains(response, '<h2>')  # markdown became HTML
            self.assertNotContains(response, '{{')  # template variables were filled in
            self.assertNotContains(response, '{%')

    def test_signed_in_users_see_it_in_the_app_layout(self):
        make_requester('reader')
        self.client.login(username='reader', password='x')
        response = self.client.get(reverse('privacy'))
        self.assertContains(response, 'id="sidebar-drawer"')

    def test_the_footer_links_to_both(self):
        response = self.client.get(reverse('password_reset'))
        self.assertContains(response, reverse('terms'))
        self.assertContains(response, reverse('privacy'))

    def test_the_font_is_served_from_our_own_static_files(self):
        response = self.client.get(reverse('terms'))
        self.assertContains(response, 'fonts/ibm-plex-mono-latin-400-normal.woff2')
        self.assertNotContains(response, 'fonts.googleapis.com')


from django.contrib.auth.models import User  # noqa: E402
from django.test import override_settings  # noqa: E402

from profile.decorators import get_profile  # noqa: E402

SIGNUP = {
    'email': 'new@example.org', 'first_name': 'New', 'last_name': 'Person',
    'password1': 'a-long-unusual-passphrase', 'password2': 'a-long-unusual-passphrase',
}


class TermsAgreementTests(TestCase):
    def test_signing_up_needs_the_box_ticked(self):
        response = self.client.post(reverse('signup'), SIGNUP)
        self.assertContains(response, 'agree to the terms')
        self.assertFalse(User.objects.filter(email='new@example.org').exists())

    @override_settings(TERMS_VERSION='1.0')
    def test_ticking_it_records_the_version_and_time(self):
        self.client.post(reverse('signup'), {**SIGNUP, 'accept_terms': 'on'})
        profile = get_profile(User.objects.get(email='new@example.org'))
        self.assertEqual(profile.terms_version, '1.0')
        self.assertIsNotNone(profile.terms_accepted_at)
        self.assertTrue(profile.has_accepted_terms())

    def test_the_signup_page_links_to_both_documents(self):
        response = self.client.get(reverse('signup'))
        self.assertContains(response, 'name="accept_terms"')
        self.assertContains(response, reverse('terms'))


@override_settings(TERMS_ENFORCED=True, TERMS_VERSION='2.0')
class TermsGateTests(TestCase):
    def setUp(self):
        self.user = make_requester('gated')
        self.client.login(username='gated', password='x')

    def test_someone_who_has_not_agreed_is_sent_to_the_agreement_page(self):
        response = self.client.get(reverse('request_list'))
        self.assertRedirects(response, reverse('terms_accept') + '?next=' + reverse('request_list'))

    def test_the_documents_and_the_agreement_page_stay_reachable(self):
        for name in ('terms', 'privacy', 'terms_accept'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_they_can_still_sign_out(self):
        self.assertRedirects(self.client.post(reverse('logout')), reverse('login'), fetch_redirect_response=False)

    def test_agreeing_records_it_and_returns_them_to_where_they_were(self):
        response = self.client.post(reverse('terms_accept'), {'accept_terms': 'on', 'next': reverse('request_list')})
        self.assertRedirects(response, reverse('request_list'), fetch_redirect_response=False)
        profile = get_profile(self.user)
        self.assertEqual(profile.terms_version, '2.0')
        self.assertTrue(profile.has_accepted_terms())

    def test_without_the_box_they_stay_on_the_page(self):
        response = self.client.post(reverse('terms_accept'), {'next': reverse('request_list')})
        self.assertContains(response, 'You need to agree')
        self.assertFalse(get_profile(self.user).has_accepted_terms())

    def test_a_new_version_asks_again(self):
        get_profile(self.user).accept_terms()
        with override_settings(TERMS_VERSION='3.0'):
            response = self.client.get(reverse('request_list'))
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse('terms_accept'), response.url)

    def test_next_cannot_point_off_site(self):
        response = self.client.post(reverse('terms_accept'), {'accept_terms': 'on', 'next': 'https://evil.example/'})
        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)

    @override_settings(TERMS_ENFORCED=False)
    def test_the_gate_can_be_switched_off(self):
        self.assertEqual(self.client.get(reverse('request_list')).status_code, 200)
