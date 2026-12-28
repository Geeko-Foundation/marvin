"""Delete ended sessions, and bank details that a set-up nobody finished left in the others."""

from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import BaseCommand

from profile.services.wise_verification import SESSION_KEY, verification_state


class Command(BaseCommand):
    help = 'Delete ended sessions, and drop bank details that a set-up nobody finished left in the others.'

    def handle(self, *args, **options):
        call_command('clearsessions')
        dropped = 0
        # StaleBankDetailsMiddleware does the same when the person comes back. This is for those who never do.
        for session in Session.objects.iterator():
            data = session.get_decoded()
            if SESSION_KEY in data and verification_state(data) is None:
                session.session_data = Session.objects.encode(data)
                session.save(update_fields=['session_data'])
                dropped += 1
        self.stdout.write(f'{dropped} abandoned bank set-up(s) cleared.')
