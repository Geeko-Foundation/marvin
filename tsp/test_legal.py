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
        response = self.client.get(reverse('login'))
        self.assertContains(response, reverse('terms'))
        self.assertContains(response, reverse('privacy'))

    def test_the_font_is_served_from_our_own_static_files(self):
        response = self.client.get(reverse('terms'))
        self.assertContains(response, 'fonts/ibm-plex-mono-latin-400-normal.woff2')
        self.assertNotContains(response, 'fonts.googleapis.com')
