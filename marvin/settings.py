"""
Django Development settings for marvin project.

Sensitive values are read from environment variables (loaded from `.env` via
python-dotenv). Defaults in this file are for local development and tests only.
Copy `.env.example` to `.env` and set production values there.
These settings are inherited by prod_settings.py and selectively overridden.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from .utils import env, env_bool, env_list, normalize_vapid_private_key

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / '.env')

# --- Security & Core Defaults ---

DEV_SECRET_KEY = 'django-insecure-dev-only-change-me-in-env'
PUBLISHED_SECRET_KEYS = {DEV_SECRET_KEY, 'change-me-to-a-long-random-string'}
LOCAL_HOSTS = {'localhost', '127.0.0.1', '[::1]', '0.0.0.0', 'testserver'}

SECRET_KEY = env('DJANGO_SECRET_KEY', DEV_SECRET_KEY)
DEBUG = env_bool('DEBUG', default=True)
ALLOWED_HOSTS = env_list('ALLOWED_HOSTS', 'localhost,127.0.0.1,testserver')
# Forms posted from https://<each public host> are trusted. Behind a proxy that
# does not say the request was https, Django would otherwise refuse every form.
CSRF_TRUSTED_ORIGINS = env_list('CSRF_TRUSTED_ORIGINS', ','.join(
    f"https://{'*' + host if host.startswith('.') else host}"
    for host in ALLOWED_HOSTS if host not in LOCAL_HOSTS and host != '*'
))

# Strict Cookie & Transport Security
# Sent only over HTTPS once DEBUG is off, so local development over plain
# http still keeps a session.
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # Set to True unless client-side JavaScript reads the CSRF token
# stop collisions
SESSION_COOKIE_NAME = 'marvin_sessionid'
#CSRF_COOKIE_NAME = 'marvin_csrftoken'
SECURE_SSL_REDIRECT = env_bool('SECURE_SSL_REDIRECT', default=False)
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# --- Application ---

INSTALLED_APPS = [
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django_tables2',
    'webpush',
    'django_otp',
    'django_otp.plugins.otp_totp',
    'django_otp.plugins.otp_static',
    'dbbackup',
    'payments',
    'funds',
    'profile',
    'tsp',
    'chat',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django_otp.middleware.OTPMiddleware',
    'profile.two_factor.TwoFactorMiddleware',
    'marvin.audit.AuditUserMiddleware',
    'tsp.middleware.StaleBankDetailsMiddleware',
    'tsp.middleware.RequesterOnboardingMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'marvin.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'profile.context_processors.user_profile',
                'chat.context_processors.stay_chat',
                'marvin.branding.branding',
            ],
        },
    },
]

WSGI_APPLICATION = 'marvin.wsgi.application'

CACHES = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    # Sign-in and other limits, kept apart so filling the default cache with
    # anything else cannot reset them.
    'limits': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'limits',
        # At least the longest limit window, a day.
        'TIMEOUT': 24 * 60 * 60,
        'OPTIONS': {'MAX_ENTRIES': 100_000},
    },
}


# --- Database ---

# SQLite for development. Production uses PostgreSQL (prod_settings.py), and
# ci_settings.py runs the tests against it. Payment row locks need PostgreSQL.
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}


# --- Auth ---
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LOGIN_URL = 'login'
# The name authenticator apps show next to the six-digit code.
OTP_TOTP_ISSUER = env('BRAND_APP_NAME', 'Marvin')
# Keeps authenticator secrets and backup codes out of the admin site: they are how people sign agreements.
OTP_ADMIN_HIDE_SENSITIVE_DATA = True
TWO_FACTOR_ENFORCED = env_bool('TWO_FACTOR_ENFORCED', default=False)
# The version shown at the top of templates/legal/terms.md and privacy.md. Raise it when either changes
# in a way people must agree to again; everyone is then asked at their next page (if TERMS_ENFORCED).
TERMS_VERSION = env('TERMS_VERSION', '1.1')
TERMS_ENFORCED = env_bool('TERMS_ENFORCED', default=False)
# PEM text that seals each signed agreement. Make a pair with `manage.py make_signing_cert`.
# In .env a newline is written as \n. Unset, signing is switched off rather than skipped.
AGREEMENT_SIGNING_KEY = env('AGREEMENT_SIGNING_KEY').replace('\\n', '\n')
AGREEMENT_SIGNING_CERT = env('AGREEMENT_SIGNING_CERT').replace('\\n', '\n')
APP_LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'

### chat settings
# ASGI entry point
ASGI_APPLICATION = "marvin.asgi.application"

def _channel_layers(redis_url, required=False):
    """
    Where the chat's live messages travel between processes.

    With REDIS_URL set they go through Redis, so the web server and the hourly
    housekeeping job (and any number of workers) all reach the same rooms. Without
    it they stay inside one process, which is fine for development and tests.
    """
    # The default of 24h would leave a tab that has been open for longer silently deaf.
    group_expiry = 7 * 86400
    if required and not redis_url:
        raise ImproperlyConfigured('REDIS_REQUIRED is set, but REDIS_URL is not.')
    if redis_url:
        return {
            "default": {
                "BACKEND": "channels_redis.core.RedisChannelLayer",
                # Redis URL: redis://:password@127.0.0.1:6379/0, or rediss:// for TLS,
                # or unix:///run/redis/redis.sock?db=0
                "CONFIG": {
                    "hosts": [redis_url],
                    # Keeps Marvin's keys apart if the Redis server is shared.
                    "prefix": "marvin",
                    "group_expiry": group_expiry,
                },
            }
        }
    return {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
            "CONFIG": {"group_expiry": group_expiry},
        }
    }

##redis
REDIS_URL = env('REDIS_URL', '')

# What happens if Redis is not there:
#   REDIS_REQUIRED unset or false (the default): Marvin starts anyway and logs a warning. The
#     chat works inside one process, so nobody needs Redis to run or test the app. The cost is
#     that the housekeeping job's notices (hold warnings, "no reply") are not pushed live, and
#     only one worker can run.
#   REDIS_REQUIRED true (set it in production): Marvin refuses to start, and `manage.py check`
#     fails, if REDIS_URL is empty or Redis does not answer when the server starts. A later
#     outage is not a start-up problem; chat pages reconnect once Redis is back.
REDIS_REQUIRED = env_bool('REDIS_REQUIRED', default=False)
CHANNEL_LAYERS = _channel_layers(REDIS_URL, required=REDIS_REQUIRED)

# --- i18n ---
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True
FORMAT_MODULE_PATH = ['marvin.formats']


# --- Static / media ---
STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
# Serve static files straight from app/static dirs; no collectstatic needed.
WHITENOISE_USE_FINDERS = True

# First number given to a request type that has none yet, as in TSR-001000.
# Read once, when a type's counter is created, so changing it later changes nothing.
REQUEST_NUMBER_START = int(env('REQUEST_NUMBER_START') or 1000)

MEDIA_URL = '/media/'
# Receipts and signed forms live here. On a host whose disk is replaced on
# every deploy, such as Railway, point this at a mounted volume. Nothing routes
# MEDIA_URL: files are private and only leave through document_download.
MEDIA_ROOT = Path(env('MEDIA_ROOT') or BASE_DIR / 'media')

# Backups. Once a day `manage.py daily_backup` puts an encrypted copy of the database and the uploads
# in this bucket. The server has only the public half of the key, so it cannot read them back.
BACKUP_S3_BUCKET = env('BACKUP_S3_BUCKET')
DBBACKUP_GPG_RECIPIENT = env('BACKUP_GPG_RECIPIENT')
DBBACKUP_GPG_ALWAYS_TRUST = True  # whoever imported the key on the server chose it
DBBACKUP_CLEANUP_KEEP = 30
# The files carry this name, not the server's. Those of the database also start with "default": the clean-up
# looks for that word, so with a DBBACKUP_FILENAME_TEMPLATE that leaves it out they would pile up.
DBBACKUP_HOSTNAME = env('DATABASE_NAME', 'marvin')
# The S3 library adds checksums that many hosts other than Amazon refuse.
os.environ.setdefault('AWS_REQUEST_CHECKSUM_CALCULATION', 'when_required')
os.environ.setdefault('AWS_RESPONSE_CHECKSUM_VALIDATION', 'when_required')

if BACKUP_S3_BUCKET:
    BACKUP_STORAGE = {
        'BACKEND': 'storages.backends.s3.S3Storage',
        'OPTIONS': {
            'bucket_name': env('BACKUP_S3_BUCKET'),
            'endpoint_url': env('BACKUP_S3_ENDPOINT') or None,
            'region_name': env('BACKUP_S3_REGION') or None,
            'access_key': env('BACKUP_S3_ACCESS'),
            'secret_key': env('BACKUP_S3_SECRET'),
            'location': env('BACKUP_S3_LOCATION'),
        },
    }
else:
    # For a backup made by hand. The package's own default is the folder with the uploads.
    BACKUP_STORAGE = {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
        'OPTIONS': {'location': BASE_DIR / 'backups'},
    }

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    'dbbackup': BACKUP_STORAGE,
}

DJANGO_TABLES2_TEMPLATE = 'django_tables2/daisyui.html'


# --- Payments and Wise ---
# Off runs the app without Wise: sign-up asks for no bank details and finance
# records payments made outside the app.
USE_WISE = env_bool('USE_WISE', default=True)

PAYMENTS_GATEWAYS = [
    *(['payments.gateways.wise.WiseApiGateway', 'payments.gateways.wise.WiseCsvGateway'] if USE_WISE else []),
    'payments.gateways.manual.ManualTransferGateway',
]

PAYMENTS_ADAPTERS = [
    'tsp.payables.TravelRequestPayableAdapter',
]

PAYMENTS_DEFAULT_ADAPTER = 'tsp.travelrequest'
PAYMENTS_PERMISSION_CHECK = 'profile.permissions.finance_can_process_payments'

# Event funds (the ``funds`` app). Inbound payments are supported in these currencies only,
# with this many reusable account slots per currency. Days are used for the window after an
# event in which donations are accepted and for the quarantine before a slot is reused.
FUNDS_PROVIDERS = [
    'funds.providers.manual.ManualProvider',
    *(['payments.gateways.wise_funds.WiseFundsProvider'] if USE_WISE else []),
]
# Host checks that must pass before an event's account can be closed: dotted paths to functions
# taking the event and returning a list of reasons it cannot be closed yet.
# Names an event's money account: a function taking the event and the currency.
FUNDS_ACCOUNT_NAME = 'tsp.funds_checks.account_name'
# What an event's account is compared with: a function taking the event, returning (amount, currency) or None.
FUNDS_EVENT_BUDGET = 'tsp.funds_checks.event_budget'
FUNDS_CLOSE_CHECKS = ['tsp.funds_checks.open_payments']
# Events finance can set up funding for: a function returning dicts with the event, its currency, last day and budget.
FUNDS_EVENTS = 'tsp.funds_checks.fundable_events'
# Events that may take donations: a function returning dicts with the event, its last day and currency.
FUNDS_INBOUND_EVENTS = 'tsp.funds_checks.inbound_events'
# Inbound money: matching donations to events and sweeping them into event accounts. Check it
# against the live provider before relying on it. The limit below caps what one sweep run may move,
# per currency, for the first live runs, for example {'EUR': 50}.
FUNDS_INBOUND_ENABLED = env_bool('FUNDS_INBOUND_ENABLED', default=True)
FUNDS_SWEEP_RUN_LIMIT = {}
# Reconciliation: days between full checks, and how long a balance notification waits before a
# difference is believed (the payment's own notification may still be on its way).
FUNDS_RECONCILE_DAYS = 7
FUNDS_RECONCILE_SETTLE_SECONDS = 8
FUNDS_INBOUND_CURRENCIES = ('EUR', 'GBP', 'USD')
FUNDS_POOL_SLOTS = 10
FUNDS_WINDOW_DAYS = 45
FUNDS_SUSPENSE_WARN_DAYS = 21
# 'bdde76cb-fe9b-4664-974b-c7b52f66294d',
# 1e1708a5-7117-40af-91ab-8a6f3fe15893 (4043)
# Development sandbox token. Set WISE_API_TOKEN in .env for production.
WISE_API_TOKEN = env(
    'WISE_API_TOKEN',
    '1e1708a5-7117-40af-91ab-8a6f3fe15893'
)

WISE_API_PROFILE_ID = env('WISE_API_PROFILE_ID', '')
WISE_API_SANDBOX = env_bool('WISE_API_SANDBOX', default=True)
WISE_SOURCE_CURRENCY = env('WISE_SOURCE_CURRENCY', 'EUR')

# Wise signs webhook bodies with an RSA key it publishes per environment.
# Without the key nothing delivered can be trusted, so the endpoint refuses.

# Show the Wise balance on the finance dashboard. Off here so tests never call Wise.
WISE_BALANCE_FETCH = USE_WISE and env_bool('WISE_BALANCE_FETCH', default=False)


# --- Web Push (django-webpush) ---
# Development VAPID keys. Generate your own for production, see .env.example.
_DEV_VAPID_PUBLIC_KEY = (
    'BF8UddgDIQ_Y5lfOLbOqFLyb5inEudxst2ynx6tM5G7VyPMZwBn0JjpmOfbAdfKcvpVqYZXm5D1wRP-qZVPubu4'
)
_DEV_VAPID_PRIVATE_KEY = (
    '-----BEGIN PRIVATE KEY-----\n'
    'MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQg0D5XI7xtdhp0G5SH\n'
    '7AqGGj0USFWgre8aQWVSHfnGmxihRANCAARfFHXYAyEP2OZXzi2zqhS8m+YpxLnc\n'
    'bLdsp8erTORu1cjzGcAZ9CY6Zjn2wHXynL6VamGV5uQ9cET/qmVT7m7u\n'
    '-----END PRIVATE KEY-----\n'
)


WEBPUSH_APP_BASE_URL = env('WEBPUSH_APP_BASE_URL', 'http://127.0.0.1:8000')
WEBPUSH_SETTINGS = {
    'VAPID_PUBLIC_KEY': env('VAPID_PUBLIC_KEY', _DEV_VAPID_PUBLIC_KEY),
    'VAPID_PRIVATE_KEY': normalize_vapid_private_key(env('VAPID_PRIVATE_KEY') or _DEV_VAPID_PRIVATE_KEY),
    'VAPID_ADMIN_EMAIL': env('VAPID_ADMIN_EMAIL', 'admin@marvin.local'),
}


# --- Currencies ---
# Currencies the committee approves in, which are the ones finance pays from.
PAYOUT_CURRENCIES = env_list('PAYOUT_CURRENCIES', 'EUR,USD,GBP')

# Approximate conversions. Today's rate comes from ExchangeRate-API when a key
# is set; past days, needed for the 90-day average, come from the European
# Central Bank's free reference rates either way.
EXCHANGE_RATE_API_KEY = env('EXCHANGE_RATE_API_KEY')
EXCHANGE_RATE_API_URL = env('EXCHANGE_RATE_API_URL', 'https://v6.exchangerate-api.com/v6')
EXCHANGE_RATES_URL = env('EXCHANGE_RATES_URL', 'https://api.frankfurter.dev/v1')
EXCHANGE_RATES_FETCH = env_bool('EXCHANGE_RATES_FETCH', default=False)


# --- Logging ---
LOG_DIR = BASE_DIR / 'logs'
LOG_DIR.mkdir(exist_ok=True)

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'wise': {
            'format': '[{asctime}] {levelname} {name}: {message}',
            'style': '{',
            'datefmt': '%Y-%m-%d %H:%M:%S',
        },
    },
    'handlers': {
        'wise_console': {
            'class': 'logging.StreamHandler',
            'formatter': 'wise',
        },
        # Kept to about 25 MB. On a host that replaces its disk per deploy,
        # the console copy, which the host keeps, is the one that survives.
        'wise_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': LOG_DIR / 'wise.log',
            'maxBytes': 5 * 1024 * 1024,
            'backupCount': 4,
            'formatter': 'wise',
        },
    },
    'loggers': {
        'marvin.wise': {
            'handlers': ['wise_console', 'wise_file'],
            'level': 'INFO',
            'propagate': False,
        },
        # The chat: start-up notices such as a missing Redis, and failed hotel emails.
        'marvin.chat': {
            'handlers': ['wise_console'],
            'level': 'WARNING',
            'propagate': False,
        },
    },
}


# How long after an event someone may still claim. An organisation can set
# its own; an individual event can override it.
REIMBURSEMENT_WINDOW_DAYS = int(env('REIMBURSEMENT_WINDOW_DAYS', '30'))

# How long after an event someone may still ask for support, for travel
# already taken. A date set on the event closes requests sooner.
REQUEST_GRACE_DAYS = int(env('REQUEST_GRACE_DAYS', '7'))


# --- Branding ---
# Everything a fork needs to change to make this its own.

BRAND_APP_NAME = env('BRAND_APP_NAME', 'Marvin')
BRAND_ORG_NAME = env('BRAND_ORG_NAME', 'DEMO CORPORATION')
BRAND_TAGLINE = env('BRAND_TAGLINE', 'Travel Support Partner')
# Marvin's own joke. A fork sets this empty to drop the line.
BRAND_STRAPLINE = env('BRAND_STRAPLINE', 'Your Travel Assistant')
# The travel support policy people agree to. Linked from the menu once set.
BRAND_POLICY_URL = env('BRAND_POLICY_URL', 'https://geekos.org/travel-policy/')
# The AGPL asks that people using the site can get its source. A fork points this at its own repository.
BRAND_SOURCE_URL = env('BRAND_SOURCE_URL', 'https://github.com/Geeko-Foundation/marvin')

# Theme names built into static/css/styles.css (see css_build/app.css).
BRAND_THEME_LIGHT = env('BRAND_THEME_LIGHT', 'geeko-light')
BRAND_THEME_DARK = env('BRAND_THEME_DARK', 'geeko-dark')


# --- Email ---
MAILERS = {
    'default': {
        'BACKEND': "django.core.mail.backends.smtp.EmailBackend",
        'OPTIONS': {
            'host': env('EMAIL_HOST', 'localhost'),
            'port': env('EMAIL_PORT', 25),
            'use_tls': env_bool('EMAIL_TLS', default=True),
            'username': env('EMAIL_HOST_USER', ''),
            'password': env('EMAIL_HOST_PASSWORD', ''),
            # Seconds. A mail server that does not answer must not hold up the page that sends the email.
            'timeout': 10,
        },
    },
}
# The From address of every email. It is a setting of its own, not a mailer option.
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL', 'webmaster@localhost')

# Where links in notification emails point.
SITE_BASE_URL = env('SITE_BASE_URL', env('WEBPUSH_APP_BASE_URL', 'http://127.0.0.1:8000'))
# wise sandbox
WISE_WEBHOOK_PUBLIC_KEY = env('WISE_WEBHOOK_PUBLIC_KEY').replace('\\n', '\n') or """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAwpb91cEYuyJNQepZAVfP
ZIlPZfNUefH+n6w9SW3fykqKu938cR7WadQv87oF2VuT+fDt7kqeRziTmPSUhqPU
ys/V2Q1rlfJuXbE+Gga37t7zwd0egQ+KyOEHQOpcTwKmtZ81ieGHynAQzsn1We3j
wt760MsCPJ7GMT141ByQM+yW1Bx+4SG3IGjXWyqOWrcXsxAvIXkpUD/jK/L958Cg
nZEgz0BSEh0QxYLITnW1lLokSx/dTianWPFEhMC9BgijempgNXHNfcVirg1lPSyg
z7KqoKUN0oHqWLr2U1A+7kqrl6O2nx3CKs1bj1hToT1+p4kcMoHXA7kA+VBLUpEs
VwIDAQAB
-----END PUBLIC KEY-----"""
