"""People's pictures and event pictures: uploads are shrunk to a clean JPEG and shown instead of initials (#99)."""

import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from chat.people import person
from profile.models import Avatar
from tsp.models import EventPicture
from tsp.tests import make_committee, make_event, make_requester


def picture(size=(600, 400), fmt='PNG', name='me.png'):
    out = io.BytesIO()
    Image.new('RGB', size, 'red').save(out, fmt)
    return SimpleUploadedFile(name, out.getvalue(), content_type='image/png')


class AvatarTests(TestCase):
    def setUp(self):
        self.user = make_requester('pic')
        self.client.force_login(self.user)

    def test_an_upload_is_kept_as_a_small_square_jpeg_and_replaces_the_initial(self):
        self.client.post(reverse('avatar_update'), {'picture': picture()})
        stored = Image.open(io.BytesIO(bytes(Avatar.objects.get(user=self.user).data)))
        self.assertEqual((stored.format, stored.size), ('JPEG', Avatar.SIZE))
        served = self.client.get(reverse('avatar', args=[self.user.pk]))
        self.assertEqual(served['Content-Type'], 'image/jpeg')
        self.assertContains(self.client.get(reverse('profile')), reverse('avatar', args=[self.user.pk]) + '?v=')
        self.user.refresh_from_db()
        self.assertTrue(person(self.user)['avatar'].startswith(reverse('avatar', args=[self.user.pk])))

    def test_something_that_is_not_a_picture_is_refused(self):
        bad = SimpleUploadedFile('x.png', b'<script>alert(1)</script>', content_type='image/png')
        response = self.client.post(reverse('avatar_update'), {'picture': bad}, follow=True)
        self.assertContains(response, 'Not a usable picture')
        self.assertFalse(Avatar.objects.exists())

    def test_removing_goes_back_to_the_initial(self):
        self.client.post(reverse('avatar_update'), {'picture': picture()})
        self.client.post(reverse('avatar_update'), {'remove': '1'})
        self.assertFalse(Avatar.objects.exists())
        self.assertEqual(self.client.get(reverse('avatar', args=[self.user.pk])).status_code, 404)
        self.user.refresh_from_db()
        self.assertIsNone(person(self.user)['avatar'])


class EventPictureTests(TestCase):
    def setUp(self):
        self.event = make_event()

    def test_the_committee_sets_a_wide_picture_that_shows_on_the_card(self):
        self.client.force_login(make_committee('cpic'))
        self.client.post(reverse('event_picture_update', args=[self.event.pk]), {'picture': picture()})
        stored = Image.open(io.BytesIO(bytes(EventPicture.objects.get(event=self.event).data)))
        self.assertEqual(stored.size, EventPicture.SIZE)
        self.assertContains(self.client.get(reverse('event_list')), reverse('event_picture', args=[self.event.pk]))

    def test_an_organiser_may_set_it_but_another_requester_may_not(self):
        organiser = make_requester('opic')
        self.event.organizers.add(organiser)
        self.client.force_login(organiser)
        self.client.post(reverse('event_picture_update', args=[self.event.pk]), {'picture': picture()})
        self.assertTrue(EventPicture.objects.filter(event=self.event).exists())
        self.client.force_login(make_requester('other'))
        response = self.client.post(reverse('event_picture_update', args=[self.event.pk]), {'remove': '1'})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(EventPicture.objects.filter(event=self.event).exists())
