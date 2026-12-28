"""
Production Django settings for marvin project.

Inherits all defaults from standard settings and applies hardened
production security, performance optimizations, and strict environment validation.
"""

from .settings import *
from .utils import env, env_bool
from django.core.exceptions import ImproperlyConfigured

# ==============================================================================
# CORE & SECURITY
# ==============================================================================

# Ensure DEBUG is strictly disabled in production
DEBUG = False

# Enforce explicit SECRET_KEY configuration
if not SECRET_KEY or SECRET_KEY in PUBLISHED_SECRET_KEYS:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set in production to an unguessable string."
    )

# Enforce explicit ALLOWED_HOSTS configuration
if not ALLOWED_HOSTS or set(ALLOWED_HOSTS).issubset(LOCAL_HOSTS):
    raise ImproperlyConfigured(
        "ALLOWED_HOSTS must be configured with production domain(s)."
    )

# Strict Cookie & Transport Security
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # Set to True unless client-side JavaScript reads the CSRF token

SECURE_SSL_REDIRECT = env_bool('SECURE_SSL_REDIRECT', default=True)
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# HTTP Strict Transport Security (1 year + subdomains)
SECURE_HSTS_SECONDS = int(env('SECURE_HSTS_SECONDS', str(31536000)))
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=True)
SECURE_HSTS_PRELOAD = env_bool('SECURE_HSTS_PRELOAD', default=True)

# Frame and content sniffing protections
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

# ==============================================================================
# PERFORMANCE & DATABASE
# ==============================================================================

# PostgreSQL. Only the credentials belong in .env; the rest are the usual
# defaults, which a host such as Railway can still override.
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': env('DATABASE_NAME', 'marvin'),
        'USER': env('DATABASE_USER'),
        'PASSWORD': env('DATABASE_PASSWORD'),
        'HOST': env('DATABASE_HOST', 'localhost'),
        'PORT': env('DATABASE_PORT', '5432'),
        # No CONN_MAX_AGE: uvicorn gives every request its own thread, so a kept connection is never used
        # again, and a rush of visitors would run into PostgreSQL's limit.
    }
}

# Sign-in and other limits in the database, so every worker shares the counts
# and a deploy does not reset them. The table is made by createcachetable.
CACHES['limits'] = {
    'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
    'LOCATION': 'marvin_limits',
    'TIMEOUT': CACHES['limits']['TIMEOUT'],
    'OPTIONS': {'MAX_ENTRIES': 100_000},
}


# ==============================================================================
# STATIC & MEDIA ASSETS
# ==============================================================================

# Optimize static file serving via WhiteNoise manifest storage (gzip/brotli + long cache)
WHITENOISE_USE_FINDERS = False

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# ==============================================================================
# INTEGRATIONS & THIRD-PARTY SERVICES
# ==============================================================================

# Wise API Production defaults
WISE_API_SANDBOX = env_bool('WISE_API_SANDBOX', default=False)

# Two-Factor Authentication enforcement
TWO_FACTOR_ENFORCED = env_bool('TWO_FACTOR_ENFORCED', default=True)

# Ask everyone to agree to the current terms before they carry on.
TERMS_ENFORCED = env_bool('TERMS_ENFORCED', default=True)

# Live exchange rates fetching
EXCHANGE_RATES_FETCH = env_bool('EXCHANGE_RATES_FETCH', default=True)
WISE_BALANCE_FETCH = USE_WISE and env_bool('WISE_BALANCE_FETCH', default=True)

#  request timeout
REQUEST_GRACE_DAYS = int(env('REQUEST_GRACE_DAYS', '14'))
# request number start
REQUEST_NUMBER_START = 1000
# brand org name - used in certs
BRAND_ORG_NAME = env('BRAND_ORG_NAME', 'Geeko Foundation UK')

# ==============================================================================
# LOGGING
# ==============================================================================

# Stream structured logs to stdout/stderr for container / host log collectors
LOGGING['handlers']['console'] = {
    'class': 'logging.StreamHandler',
    'formatter': 'wise',
}
LOGGING['root'] = {
    'handlers': ['console'],
    'level': env('LOG_LEVEL', 'INFO'),
}

# Wise's webhook signing key for this environment, from their docs. Needed
# only if you subscribe to transfer state changes. Newlines may be written \n.
WISE_WEBHOOK_PUBLIC_KEY="""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAvO8vXV+JksBzZAY6GhSO
XdoTCfhXaaiZ+qAbtaDBiu2AGkGVpmEygFmWP4Li9m5+Ni85BhVvZOodM9epgW3F
bA5Q1SexvAF1PPjX4JpMstak/QhAgl1qMSqEevL8cmUeTgcMuVWCJmlge9h7B1CS
D4rtlimGZozG39rUBDg6Qt2K+P4wBfLblL0k4C4YUdLnpGYEDIth+i8XsRpFlogx
CAFyH9+knYsDbR43UJ9shtc42Ybd40Afihj8KnYKXzchyQ42aC8aZ/h5hyZ28yVy
Oj3Vos0VdBIs/gAyJ/4yyQFCXYte64I7ssrlbGRaco4nKF3HmaNhxwyKyJafz19e
HwIDAQAB
-----END PUBLIC KEY-----"""
