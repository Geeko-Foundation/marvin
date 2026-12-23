"""A small picture for a hotel, taken from the preview image its own page publishes.

Chat and social apps build link previews the same way: read the page's
``og:image`` tag, fetch that image once, shrink it and keep their own copy.
The organiser types the URL, so the server fetching it must not be turned
against the network it runs in. Every connection is checked at the moment it
is made, so a redirect or a changing DNS answer cannot reach an internal address.
"""

from __future__ import annotations

import io
import ipaddress
import logging
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image, ImageOps, UnidentifiedImageError
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.poolmanager import PoolManager

logger = logging.getLogger('marvin.chat')

# Shown at 100x60. Kept at twice that so it stays sharp on high-density screens.
WIDTH, HEIGHT = 200, 120

MAX_REDIRECTS = 3
TIMEOUT = (3, 5)                  # connect, read: seconds
MAX_PAGE_BYTES = 512 * 1024       # the tags are in <head>; no need for more
MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_IMAGE_PIXELS = 30_000_000     # refuses decompression bombs
ALLOWED_PORTS = {80, 443}
ALLOWED_FORMATS = {'JPEG', 'PNG', 'WEBP', 'GIF'}
USER_AGENT = 'Marvin-link-preview/1.0'


class Refused(Exception):
    """The address, the answer or the picture is not one we will use."""


def is_public(address) -> bool:
    """True for an address on the public internet, false for anything internal."""
    try:
        ip = ipaddress.ip_address(str(address).split('%')[0])
    except ValueError:
        return False
    if getattr(ip, 'ipv4_mapped', None):
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def _check_peer(sock):
    peer = sock.getpeername()[0]
    if not is_public(peer):
        sock.close()
        raise Refused('The address points inside a private network.')


class _GuardedHTTP(HTTPConnection):
    def connect(self):
        super().connect()
        _check_peer(self.sock)


class _GuardedHTTPS(HTTPSConnection):
    def connect(self):
        super().connect()
        _check_peer(self.sock)


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTP


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPS


class _GuardedAdapter(HTTPAdapter):
    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        self.poolmanager = PoolManager(num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {'http': _HTTPPool, 'https': _HTTPSPool}


def _session():
    session = requests.Session()
    session.trust_env = False          # no proxy from the environment can route around the check
    session.headers['User-Agent'] = USER_AGENT
    adapter = _GuardedAdapter(max_retries=0)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


def _validate_url(url):
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise Refused('Only web addresses are fetched.')
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    if port not in ALLOWED_PORTS:
        raise Refused('Only the standard web ports are used.')
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise Refused('The address does not resolve.') from exc
    # An early, clear refusal. The connection itself is checked again as it is made.
    if not infos or not all(is_public(info[4][0]) for info in infos):
        raise Refused('The address points inside a private network.')


def _get(url, limit, truncate=False):
    """
    GET ``url``, following a few redirects, and return (final_url, content_type, body).

    Over ``limit`` bytes it is refused, or with ``truncate`` cut short: a page's
    preview tags are at the top, so a long page is still worth reading.
    """
    session = _session()
    try:
        for _ in range(MAX_REDIRECTS + 1):
            _validate_url(url)
            with session.get(url, stream=True, timeout=TIMEOUT, allow_redirects=False) as response:
                if response.is_redirect or response.status_code in (301, 302, 303, 307, 308):
                    target = response.headers.get('Location')
                    if not target:
                        raise Refused('A redirect with nowhere to go.')
                    url = urljoin(url, target)
                    continue
                if response.status_code != 200:
                    raise Refused(f'The site answered {response.status_code}.')
                declared = response.headers.get('Content-Length')
                if not truncate and declared and declared.isdigit() and int(declared) > limit:
                    raise Refused('Too large.')
                body = bytearray()
                for chunk in response.iter_content(16 * 1024):
                    body.extend(chunk)
                    if len(body) > limit:
                        if not truncate:
                            raise Refused('Too large.')
                        del body[limit:]
                        break
                return url, response.headers.get('Content-Type', ''), bytes(body)
        raise Refused('Too many redirects.')
    finally:
        session.close()


class _PreviewParser(HTMLParser):
    """Finds the preview image tags, and stops at the end of <head>."""

    def __init__(self):
        super().__init__()
        self.found = {}

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or '') for k, v in attrs}
        if tag == 'meta':
            key = (a.get('property') or a.get('name') or '').lower()
            if key in ('og:image', 'og:image:url', 'og:image:secure_url'):
                self.found.setdefault('og', a.get('content', ''))
            elif key in ('twitter:image', 'twitter:image:src'):
                self.found.setdefault('twitter', a.get('content', ''))
        elif tag == 'link' and a.get('rel', '').lower() == 'image_src':
            self.found.setdefault('link', a.get('href', ''))


def find_preview_image(html: str, base_url: str):
    """The preview image address a page publishes, as an absolute URL, or None."""
    parser = _PreviewParser()
    head = html.split('</head>', 1)[0]
    try:
        parser.feed(head)
    except Exception:
        return None
    for key in ('og', 'twitter', 'link'):
        value = parser.found.get(key, '').strip()
        if value:
            return urljoin(base_url, value)
    return None


def shrink(data: bytes, size=(WIDTH, HEIGHT)) -> bytes:
    """Centre-crop to the thumbnail shape and re-encode, so only a clean image is kept."""
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        image = Image.open(io.BytesIO(data))
        if image.format not in ALLOWED_FORMATS:
            raise Refused('Not a picture format we use.')
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise Refused('The picture is too large.')
        if image.format == 'JPEG':
            image.draft('RGB', (size[0] * 2, size[1] * 2))    # decode smaller: far less memory
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise Refused('Not a usable picture.') from exc
    image = ImageOps.exif_transpose(image)
    if image.mode in ('RGBA', 'LA', 'P'):
        # Flatten onto white: JPEG has no transparency.
        image = image.convert('RGBA')
        flat = Image.new('RGB', image.size, 'white')
        flat.paste(image, mask=image.getchannel('A'))
        image = flat
    else:
        image = image.convert('RGB')
    image = ImageOps.fit(image, size, Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, 'JPEG', quality=80, optimize=True)   # no EXIF or other metadata is carried over
    return out.getvalue()


def from_upload(upload, size) -> bytes:
    """A picture someone uploaded, made into a clean JPEG of this size. Refused with a reason otherwise."""
    if upload is None:
        raise Refused('Choose a picture first.')
    if upload.size > MAX_IMAGE_BYTES:
        raise Refused('The picture is larger than 3 MB.')
    return shrink(upload.read(), size)


def jpeg_response(data: bytes):
    from django.http import HttpResponse

    response = HttpResponse(bytes(data), content_type='image/jpeg')
    response['Cache-Control'] = 'private, max-age=86400'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def make_thumbnail(url: str):
    """The thumbnail for a hotel's web address as JPEG bytes, or None if there is no usable one."""
    try:
        final_url, kind, body = _get(url, MAX_PAGE_BYTES, truncate=True)
        if kind.lower().startswith('image/'):
            if len(body) >= MAX_PAGE_BYTES:
                raise Refused('Too large.')
            return shrink(body)           # the address was a picture itself
        image_url = find_preview_image(body.decode('utf-8', 'replace'), final_url)
        if not image_url:
            logger.info('No thumbnail for %s: the page publishes no preview picture', urlsplit(url).hostname)
            return None
        _, kind, picture = _get(image_url, MAX_IMAGE_BYTES)
        return shrink(picture)
    except Refused as exc:
        logger.info('No thumbnail for %s: %s', urlsplit(url).hostname, exc)
    except requests.RequestException as exc:
        logger.info('No thumbnail for %s: %s', urlsplit(url).hostname, type(exc).__name__)
    except Exception:
        logger.exception('Thumbnail for %s failed', urlsplit(url).hostname)
    return None
