"""A plain warning at start-up when the chat is running without Redis.

Redis is optional: without it the chat works inside one process, which is all
development needs. It is only worth knowing about because some things need it,
so this says so once, in the log, and never stops anything from starting.
"""

from __future__ import annotations

import logging
import socket
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger('marvin.chat')

LOCAL_REDIS = ('127.0.0.1', 6379)

DEGRADED = ('Some functions are degraded: notices posted by the housekeeping job (hold warnings, '
            'no reply) are not pushed live, and Marvin must run a single worker.')


def _something_listens(address, timeout=0.3) -> bool:
    try:
        with socket.create_connection(address, timeout=timeout):
            return True
    except OSError:
        return False


def _redis_answers(url, timeout=1.0):
    """None if Redis answers a PING, otherwise a short reason. The URL (and its password) is never reported."""
    import redis
    try:
        redis.Redis.from_url(url, socket_connect_timeout=timeout, socket_timeout=timeout).ping()
    except Exception as exc:
        return type(exc).__name__
    return None


def _where(url) -> str:
    parts = urlsplit(url)
    return f'{parts.hostname}:{parts.port}' if parts.hostname else (parts.path or 'a socket')


def check_channel_layer(layers, *, required=False, probe=_something_listens, ping=_redis_answers) -> None:
    """
    Say so when the chat is not using a working Redis. ``layers`` is settings.CHANNEL_LAYERS.

    Normally only a warning. With ``required`` (REDIS_REQUIRED) it raises instead, so the
    server does not start, which is what a production server that needs Redis wants.
    """
    config = layers['default']
    if config['BACKEND'] == 'channels_redis.core.RedisChannelLayer':
        url = config['CONFIG']['hosts'][0]
        reason = ping(url)
        if reason:
            # Not merely degraded: with Redis configured and unreachable the chat cannot deliver.
            message = (f'Redis is configured ({_where(url)}) but did not answer ({reason}). '
                       'The chat cannot deliver messages until it does.')
            if required:
                raise ImproperlyConfigured(f'REDIS_REQUIRED is set. {message}')
            logger.warning(message)
        return

    if required:
        raise ImproperlyConfigured('REDIS_REQUIRED is set, but the chat is not using Redis (REDIS_URL is empty).')

    if probe(LOCAL_REDIS):
        logger.warning('A Redis server is running on %s:%s but REDIS_URL is not set, so it is not used. %s',
                       *LOCAL_REDIS, DEGRADED)
    else:
        logger.warning('A local Redis server was not found. %s', DEGRADED)
