"""Once a day, put an encrypted copy of the database and the uploads in the backup bucket."""

from datetime import date

from dbbackup.storage import get_storage
from dbbackup.utils import filename_to_date
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from marvin.mail import send_email


class Command(BaseCommand):
    help = "Make today's encrypted backup of the database and the uploads, unless it is there already."

    def handle(self, *args, **options):
        if not settings.BACKUP_S3_BUCKET:
            self.stdout.write('No backup made: BACKUP_S3_BUCKET is not set.')
            return
        try:
            self.back_up()
        except Exception as exc:
            self.tell_superusers(exc)
            raise CommandError(f'The backup failed: {exc}') from exc

    def back_up(self):
        if not settings.DBBACKUP_GPG_RECIPIENT:
            raise CommandError('BACKUP_GPG_RECIPIENT is not set, and nothing is uploaded unencrypted.')
        storage = get_storage()
        for content_type, command in (('db', 'dbbackup'), ('media', 'mediabackup')):
            # What is in the bucket decides, so a failed upload is simply tried again in the next run.
            names = storage.list_backups(content_type=content_type, encrypted=True)
            if any(filename_to_date(name).date() == date.today() for name in names):
                continue
            call_command(command, encrypt=True, compress=True, clean=True, interactive=False)
            self.stdout.write(f'{command}: done.')

    def tell_superusers(self, problem):
        """At most once a day, however often this runs."""
        if not caches['limits'].add('backup-failed', True, 24 * 60 * 60):
            return
        for user in get_user_model().objects.filter(is_superuser=True, is_active=True):
            send_email(user.email, f'{settings.BRAND_APP_NAME}: the backup failed', 'email/backup_failed.txt',
                       {'user': user, 'problem': problem})
