"""The daily backup: once a day, never unencrypted, and nobody has to find out by chance that it broke."""

import io
from datetime import datetime, timedelta
from unittest import mock

from dbbackup.utils import filename_generate
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import caches
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

COMMAND = 'profile.management.commands.daily_backup'


@override_settings(BACKUP_S3_BUCKET='bucket', DBBACKUP_GPG_RECIPIENT='marvin-backups')
class DailyBackupTests(TestCase):
    def setUp(self):
        caches['limits'].clear()
        self.addCleanup(caches['limits'].clear)
        self.bucket = {'db': [], 'media': []}   # the names of the backups that are there
        storage = mock.Mock()
        storage.list_backups.side_effect = lambda content_type, encrypted: self.bucket[content_type]
        self.made = []
        for name, value in (('get_storage', lambda: storage), ('call_command', self.make)):
            patcher = mock.patch(f'{COMMAND}.{name}', value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def make(self, command, **options):
        self.assertTrue(options['encrypt'])
        self.made.append(command)
        self.add({'dbbackup': 'db', 'mediabackup': 'media'}[command])

    def add(self, content_type, days_ago=0):
        with mock.patch('dbbackup.utils.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime.now() - timedelta(days=days_ago)
            self.bucket[content_type].append(filename_generate('x.gpg', 'marvin', content_type=content_type))

    def run_it(self):
        out = io.StringIO()
        call_command('daily_backup', stdout=out)
        return out.getvalue()

    def test_the_first_run_of_a_day_backs_up_both_and_the_next_ones_nothing(self):
        for content_type in self.bucket:
            self.add(content_type, days_ago=1)
        self.run_it()
        self.assertEqual(self.made, ['dbbackup', 'mediabackup'])
        self.run_it()
        self.assertEqual(len(self.made), 2)

    def test_a_run_makes_up_for_the_half_that_failed_before(self):
        self.add('db')
        self.run_it()
        self.assertEqual(self.made, ['mediabackup'])

    def test_without_a_bucket_nothing_happens(self):
        with override_settings(BACKUP_S3_BUCKET=''):
            self.assertIn('BACKUP_S3_BUCKET is not set', self.run_it())
        self.assertEqual(self.made, [])

    def test_without_a_key_nothing_is_uploaded(self):
        with override_settings(DBBACKUP_GPG_RECIPIENT=''), self.assertRaisesMessage(CommandError, 'nothing is uploaded unencrypted'):
            self.run_it()
        self.assertEqual(self.made, [])

    def test_superusers_are_told_about_a_failure_once_a_day(self):
        User.objects.create_superuser('root', 'root@example.org', 'pw')
        User.objects.create_user('someone', 'someone@example.org', 'pw')
        with mock.patch(f'{COMMAND}.call_command', side_effect=OSError('the bucket is <gone>')):
            for _ in range(2):
                with self.assertRaisesMessage(CommandError, 'The backup failed: the bucket is <gone>'):
                    self.run_it()
        self.assertEqual([m.to for m in mail.outbox], [['root@example.org']])
        self.assertIn('the bucket is <gone>', mail.outbox[0].body)

    def test_a_backup_made_by_hand_never_lands_between_the_uploads(self):
        location = settings.STORAGES['dbbackup']['OPTIONS'].get('location')
        self.assertNotEqual(location, settings.MEDIA_ROOT)
        self.assertNotIn(settings.MEDIA_ROOT, location.parents)
