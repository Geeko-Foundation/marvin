import os
import re
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parent.parent

# Settings are read once at start-up, so each case starts a fresh interpreter
# with only the environment a deployment would have, and no local .env.
PROBE = '''
import os, dotenv
dotenv.load_dotenv = lambda *a, **k: None
import django
try:
    django.setup()
    from django.conf import settings
    print('DEBUG' if settings.DEBUG else 'LIVE', settings.SESSION_COOKIE_SECURE,
          settings.DATABASES['default'].get('CONN_MAX_AGE', 0))
except Exception as exc:
    print('REFUSED', type(exc).__name__)
'''


def start(settings_module='marvin.settings', **env):
    clean = {k: v for k, v in os.environ.items()
             if k not in ('DJANGO_SECRET_KEY', 'DEBUG', 'ALLOWED_HOSTS', 'DJANGO_SETTINGS_MODULE')}
    clean['DJANGO_SETTINGS_MODULE'] = settings_module
    clean.update(env)
    result = subprocess.run([sys.executable, '-c', PROBE], cwd=ROOT, env=clean,
                            capture_output=True, text=True, timeout=60)
    return result.stdout.strip()


class ProductionSettingsTests(SimpleTestCase):
    """A site people can reach never runs on a key published in this repository."""

    def test_a_fresh_clone_runs_with_dev_defaults(self):
        self.assertEqual(start(), 'DEBUG False 0')

    def test_prod_settings_refuses_default_or_missing_secret_key(self):
        for key in (None, '', 'django-insecure-dev-only-change-me-in-env',
                    'change-me-to-a-long-random-string'):
            with self.subTest(key=key):
                env = {'ALLOWED_HOSTS': 'tsp.example.org'}
                if key is not None:
                    env['DJANGO_SECRET_KEY'] = key
                self.assertEqual(start(settings_module='marvin.prod_settings', **env),
                                 'REFUSED ImproperlyConfigured')

    def test_prod_settings_refuses_localhost_only_hosts(self):
        self.assertEqual(
            start(settings_module='marvin.prod_settings',
                  DJANGO_SECRET_KEY='valid-production-secret-key',
                  ALLOWED_HOSTS='localhost,127.0.0.1'),
            'REFUSED ImproperlyConfigured'
        )

    def test_prod_settings_runs_live_and_keeps_no_database_connections(self):
        self.assertEqual(
            start(settings_module='marvin.prod_settings',
                  DJANGO_SECRET_KEY='valid-production-secret-key',
                  ALLOWED_HOSTS='tsp.example.org'),
            'LIVE True 0'
        )


class BackupSettingsTests(SimpleTestCase):
    def test_env_example_names_the_values_that_are_read(self):
        """A value under another name is ignored without a word, and then there are no backups."""
        described = set(re.findall(r'^# (BACKUP_\w+)=', (ROOT / '.env.example').read_text(), re.M))
        read = set(re.findall(r"env\('(BACKUP_\w+)'", (ROOT / 'marvin/settings.py').read_text()))
        self.assertEqual(described, read)


class DependencyFilesTests(SimpleTestCase):
    def test_everything_in_requirements_txt_is_in_the_lock_file(self):
        """Dependabot proposes no Python updates at all while one package has no locked version."""
        named = set(re.findall(r'^[\w.-]+', (ROOT / 'requirements.txt').read_text(), re.M))
        locked = set(re.findall(r'^name = "(.+)"', (ROOT / 'uv.lock').read_text(), re.M))
        self.assertEqual(named - locked, set())


class MailSettingsTests(SimpleTestCase):
    """The configured mailer can be built. Tests swap in an in-memory one, so check it in a fresh process."""

    def test_the_mailer_accepts_its_options(self):
        code = ('from django.core.mail import get_connection; '
                'get_connection(fail_silently=True); print("ok")')
        result = subprocess.run(
            [sys.executable, '-c', f'import django; django.setup(); {code}'],
            env={**os.environ, 'DJANGO_SETTINGS_MODULE': 'marvin.settings'},
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(result.stdout.strip(), 'ok', result.stderr[-300:])


class TrustedOriginsTests(SimpleTestCase):
    """Forms from the site's own https address are trusted without extra setup."""

    def settings_with(self, **env):
        code = 'from django.conf import settings; print(settings.CSRF_TRUSTED_ORIGINS)'
        clean = {k: v for k, v in os.environ.items() if not k.startswith(('CSRF_', 'ALLOWED_'))}
        result = subprocess.run(
            [sys.executable, '-c', f'import django; django.setup(); {code}'],
            env={**clean, 'DJANGO_SETTINGS_MODULE': 'marvin.settings', **env},
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def test_public_hosts_are_trusted_over_https(self):
        self.assertEqual(
            self.settings_with(ALLOWED_HOSTS='travel.geekos.org,.example.org,localhost'),
            "['https://travel.geekos.org', 'https://*.example.org']",
        )

    def test_an_explicit_list_wins(self):
        self.assertEqual(
            self.settings_with(ALLOWED_HOSTS='travel.geekos.org', CSRF_TRUSTED_ORIGINS='http://x.test:8080'),
            "['http://x.test:8080']",
        )
