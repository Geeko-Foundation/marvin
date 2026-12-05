import io
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from PIL import Image

from chat import services, thumbnails
from chat.models import LodgingInquiry, LodgingThumbnail
from chat.tests import LodgingBase


def picture(size=(640, 480), mode='RGB', fmt='PNG', color=(200, 30, 30)):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, fmt)
    return out.getvalue()


PAGE = '''<html><head><title>Hotel</title>
<meta property="og:image" content="/img/hero.jpg">
<meta name="twitter:image" content="https://cdn.example/other.jpg">
</head><body><img src="/ignored.png"></body></html>'''


class AddressTests(TestCase):
    def test_internal_addresses_are_not_public(self):
        for address in ('127.0.0.1', '10.1.2.3', '192.168.0.9', '172.16.5.5', '169.254.169.254',
                        '0.0.0.0', '::1', 'fe80::1', 'fc00::1', '::ffff:127.0.0.1', '100.64.0.1', 'nonsense'):
            self.assertFalse(thumbnails.is_public(address), address)

    def test_ordinary_addresses_are_public(self):
        for address in ('93.184.216.34', '8.8.8.8', '2606:4700:4700::1111'):
            self.assertTrue(thumbnails.is_public(address), address)


class UrlRuleTests(TestCase):
    def check(self, url):
        with self.assertRaises(thumbnails.Refused):
            thumbnails._validate_url(url)

    def test_only_web_addresses_on_web_ports(self):
        self.check('file:///etc/passwd')
        self.check('ftp://example.com/x')
        self.check('http://example.com:22/')
        self.check('http://example.com:6379/')
        self.check('http:///nohost')

    def test_a_name_that_resolves_inside_is_refused(self):
        fake = [(2, 1, 6, '', ('10.0.0.5', 80))]
        with mock.patch('chat.thumbnails.socket.getaddrinfo', return_value=fake):
            self.check('http://looks-public.example/')

    def test_one_internal_answer_among_public_ones_is_refused(self):
        fake = [(2, 1, 6, '', ('93.184.216.34', 80)), (2, 1, 6, '', ('127.0.0.1', 80))]
        with mock.patch('chat.thumbnails.socket.getaddrinfo', return_value=fake):
            self.check('http://mixed.example/')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        self.wfile.write(b'<html><head><meta property="og:image" content="/x.png"></head></html>')

    def log_message(self, *args):
        pass


class RealConnectionTests(TestCase):
    """The check is made on the connection itself, so it holds even if the earlier name check were skipped."""

    def test_a_real_local_server_cannot_be_reached(self):
        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/'
            # Skip the early check, to prove the connection-level one is enough.
            with mock.patch('chat.thumbnails._validate_url'):
                with self.assertRaises(Exception) as caught:
                    thumbnails._get(url, 10_000)
            self.assertIn('private network', str(caught.exception))
        finally:
            server.shutdown()
            server.server_close()

    def test_make_thumbnail_returns_nothing_for_an_internal_address(self):
        self.assertIsNone(thumbnails.make_thumbnail('http://127.0.0.1:80/'))
        self.assertIsNone(thumbnails.make_thumbnail('http://169.254.169.254/latest/meta-data/'))


class ParsingTests(TestCase):
    def test_prefers_og_image_and_resolves_relative_addresses(self):
        self.assertEqual(thumbnails.find_preview_image(PAGE, 'https://hotel.example/a/b'),
                         'https://hotel.example/img/hero.jpg')

    def test_falls_back_to_twitter_then_link(self):
        html = '<head><meta name="twitter:image" content="t.jpg"><link rel="image_src" href="l.jpg"></head>'
        self.assertEqual(thumbnails.find_preview_image(html, 'https://h.example/dir/'), 'https://h.example/dir/t.jpg')
        html = '<head><link rel="image_src" href="l.jpg"></head>'
        self.assertEqual(thumbnails.find_preview_image(html, 'https://h.example/'), 'https://h.example/l.jpg')

    def test_nothing_published_gives_none_and_the_body_is_ignored(self):
        self.assertIsNone(thumbnails.find_preview_image('<head></head><body><img src="a.png"></body>', 'https://h.example/'))
        self.assertIsNone(thumbnails.find_preview_image('<head></head><meta property="og:image" content="late.png">', 'https://h.example/'))


class ShrinkTests(TestCase):
    def test_result_is_a_jpeg_of_the_thumbnail_size(self):
        out = Image.open(io.BytesIO(thumbnails.shrink(picture((1600, 900)))))
        self.assertEqual(out.format, 'JPEG')
        self.assertEqual(out.size, (200, 120))

    def test_tall_and_transparent_pictures_work(self):
        out = Image.open(io.BytesIO(thumbnails.shrink(picture((300, 900), mode='RGBA', color=(0, 0, 0, 0)))))
        self.assertEqual(out.size, (200, 120))
        self.assertEqual(out.mode, 'RGB')

    def test_metadata_is_not_carried_over(self):
        source = io.BytesIO()
        image = Image.new('RGB', (400, 300), 'red')
        exif = Image.Exif()
        exif[0x010E] = 'secret description'
        image.save(source, 'JPEG', exif=exif)
        self.assertNotIn(b'secret description', thumbnails.shrink(source.getvalue()))

    def test_things_that_are_not_pictures_are_refused(self):
        for data in (b'<html>nope</html>', b'', b'GIF89a-broken', b'\x89PNG\r\n\x1a\n' + b'0' * 20):
            with self.assertRaises(thumbnails.Refused):
                thumbnails.shrink(data)

    def test_an_enormous_picture_is_refused(self):
        with mock.patch.object(thumbnails, 'MAX_IMAGE_PIXELS', 1000):
            with self.assertRaises(thumbnails.Refused):
                thumbnails.shrink(picture((100, 100)))

    def test_other_formats_are_refused(self):
        out = io.BytesIO()
        Image.new('RGB', (50, 50)).save(out, 'BMP')
        with self.assertRaises(thumbnails.Refused):
            thumbnails.shrink(out.getvalue())


class MakeTests(TestCase):
    def fake_get(self, answers):
        def get(url, limit, truncate=False):
            return answers[url]
        return get

    def test_page_then_picture(self):
        answers = {
            'https://hotel.example/': ('https://hotel.example/', 'text/html; charset=utf-8', PAGE.encode()),
            'https://hotel.example/img/hero.jpg': ('https://hotel.example/img/hero.jpg', 'image/jpeg', picture()),
        }
        with mock.patch('chat.thumbnails._get', self.fake_get(answers)):
            data = thumbnails.make_thumbnail('https://hotel.example/')
        self.assertEqual(Image.open(io.BytesIO(data)).size, (200, 120))

    def test_an_address_that_is_itself_a_picture(self):
        answers = {'https://h.example/p.png': ('https://h.example/p.png', 'image/png', picture())}
        with mock.patch('chat.thumbnails._get', self.fake_get(answers)):
            self.assertIsNotNone(thumbnails.make_thumbnail('https://h.example/p.png'))

    def test_a_page_without_a_preview_gives_nothing(self):
        answers = {'https://h.example/': ('https://h.example/', 'text/html', b'<head></head>')}
        with mock.patch('chat.thumbnails._get', self.fake_get(answers)):
            self.assertIsNone(thumbnails.make_thumbnail('https://h.example/'))

    def test_a_preview_that_is_not_a_picture_gives_nothing(self):
        answers = {
            'https://h.example/': ('https://h.example/', 'text/html', PAGE.encode()),
            'https://h.example/img/hero.jpg': ('https://h.example/img/hero.jpg', 'image/jpeg', b'<script>x</script>'),
        }
        with mock.patch('chat.thumbnails._get', self.fake_get(answers)):
            self.assertIsNone(thumbnails.make_thumbnail('https://h.example/'))

    def test_a_network_failure_gives_nothing_and_does_not_raise(self):
        import requests
        with mock.patch('chat.thumbnails._get', side_effect=requests.ConnectionError('down')):
            self.assertIsNone(thumbnails.make_thumbnail('https://h.example/'))

    def test_a_redirect_into_the_network_is_refused(self):
        sequence = iter([
            mock.Mock(is_redirect=True, status_code=302, headers={'Location': 'http://169.254.169.254/'}),
        ])

        class Response:
            def __init__(self, inner):
                self.inner = inner
                self.is_redirect, self.status_code, self.headers = inner.is_redirect, inner.status_code, inner.headers

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        session = mock.Mock()
        session.get = lambda url, **kw: Response(next(sequence))
        public = [(2, 1, 6, '', ('93.184.216.34', 443))]
        with mock.patch('chat.thumbnails._session', return_value=session), \
                mock.patch('chat.thumbnails.socket.getaddrinfo', side_effect=lambda host, *a, **k: public if host == 'hotel.example' else [(2, 1, 6, '', ('169.254.169.254', 80))]):
            with self.assertRaises(thumbnails.Refused):
                thumbnails._get('https://hotel.example/', 1000)


class StoreAndServeTests(LodgingBase):
    def add_url(self):
        return reverse('lodging_accommodation', args=[self.event.pk])

    def post_hotel(self):
        return self.client.post(self.add_url(), {
            'hotel_name': 'Ibis', 'hotel_url': 'https://ibis.example', 'contact_email': 'd@ibis.example',
            'asked_check_in': '2027-06-13', 'asked_check_out': '2027-06-17', 'asked_guests': '2',
            'asked_currency': 'EUR', 'asked_rate': '85'})

    def test_adding_a_hotel_fetches_its_picture_after_the_request(self):
        self.client.force_login(self.organiser)
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=thumbnails.shrink(picture())):
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                self.post_hotel()
            self.assertEqual(len(callbacks), 1)
            hotel = LodgingInquiry.objects.get(hotel_name='Ibis')
            self.assertFalse(hotel.has_thumbnail)             # nobody waited for it
            services.fetch_thumbnail(hotel.pk)                # what the background thread runs
        hotel.refresh_from_db()
        self.assertTrue(hotel.has_thumbnail)
        self.assertIsNotNone(hotel.thumbnail_checked_at)
        self.assertEqual(LodgingThumbnail.objects.filter(inquiry=hotel).count(), 1)

    def test_a_hotel_without_a_website_is_not_fetched(self):
        self.hotel.hotel_url = ''
        self.hotel.save()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            services.schedule_thumbnail(self.hotel)
        self.assertEqual(callbacks, [])

    def test_a_miss_is_recorded_and_leaves_the_placeholder(self):
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=None):
            self.assertFalse(services.fetch_thumbnail(self.hotel.pk))
        self.hotel.refresh_from_db()
        self.assertFalse(self.hotel.has_thumbnail)
        self.assertIsNotNone(self.hotel.thumbnail_checked_at)

    def test_a_later_miss_removes_an_old_picture(self):
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=thumbnails.shrink(picture())):
            services.fetch_thumbnail(self.hotel.pk)
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=None):
            services.fetch_thumbnail(self.hotel.pk)
        self.assertFalse(LodgingThumbnail.objects.filter(inquiry=self.hotel).exists())

    def serve(self, user):
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=thumbnails.shrink(picture())):
            services.fetch_thumbnail(self.hotel.pk)
        self.client.force_login(user)
        return self.client.get(reverse('lodging_thumb', args=[self.hotel.pk]))

    def test_the_organiser_sees_it_as_a_private_jpeg(self):
        response = self.serve(self.organiser)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertIn('private', response['Cache-Control'])
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(Image.open(io.BytesIO(response.content)).size, (200, 120))

    def test_members_of_the_room_see_it_and_other_people_do_not(self):
        services.open_room(self.event, self.organiser)
        self.assertEqual(self.serve(self.traveller).status_code, 200)
        self.assertEqual(self.serve(self.drafter).status_code, 404)

    def test_signed_out_visitors_are_sent_to_sign_in(self):
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=thumbnails.shrink(picture())):
            services.fetch_thumbnail(self.hotel.pk)
        self.assertEqual(self.client.get(reverse('lodging_thumb', args=[self.hotel.pk])).status_code, 302)

    def test_the_pages_show_the_picture_or_an_initial(self):
        self.client.force_login(self.organiser)
        page = self.client.get(self.add_url()).content.decode()
        self.assertIn('aria-hidden="true">H</div>', page)           # Hotel Centre: placeholder
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=thumbnails.shrink(picture())):
            services.fetch_thumbnail(self.hotel.pk)
        page = self.client.get(self.add_url()).content.decode()
        self.assertIn(reverse('lodging_thumb', args=[self.hotel.pk]), page)
        self.assertIn('width="100" height="60"', page)

    def test_refresh_needs_a_manager_and_a_website(self):
        url = reverse('lodging_thumb_refresh', args=[self.event.pk, self.hotel.pk])
        self.client.force_login(self.traveller)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.organiser)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.client.post(url)
        self.assertEqual(len(callbacks), 1)

    def test_housekeeping_tries_hotels_never_tried(self):
        with mock.patch('chat.thumbnails.make_thumbnail', return_value=thumbnails.shrink(picture())):
            done = services.run_housekeeping()
        self.assertEqual(done['pictures'], 1)
        self.hotel.refresh_from_db()
        self.assertTrue(self.hotel.has_thumbnail)
        with mock.patch('chat.thumbnails.make_thumbnail') as again:
            services.run_housekeeping()
        again.assert_not_called()


class TruncationTests(TestCase):
    """The tags are at the top of a page, so a long page is read as far as the limit, not refused."""

    def serve(self, body, truncate):
        class Resp:
            is_redirect = False
            status_code = 200
            headers = {'Content-Type': 'text/html', 'Content-Length': str(len(body))}

            def iter_content(self, size):
                for i in range(0, len(body), size):
                    yield body[i:i + size]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        session = mock.Mock()
        session.get = lambda url, **kw: Resp()
        public = [(2, 1, 6, '', ('93.184.216.34', 443))]
        with mock.patch('chat.thumbnails._session', return_value=session), \
                mock.patch('chat.thumbnails.socket.getaddrinfo', return_value=public):
            return thumbnails._get('https://h.example/', 1000, truncate=truncate)

    def test_a_long_page_is_cut_when_asked(self):
        body = b'<head><meta property="og:image" content="a.png"></head>' + b'x' * 5000
        self.assertEqual(len(self.serve(body, truncate=True)[2]), 1000)

    def test_a_long_download_is_refused_otherwise(self):
        with self.assertRaises(thumbnails.Refused):
            self.serve(b'x' * 5000, truncate=False)
