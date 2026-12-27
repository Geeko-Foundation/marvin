"""Zip an event's uploaded documents for record keeping, then optionally clear them."""
import csv
import io
import zipfile
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from marvin.validators import spreadsheet_safe
from profile.audit_log import record as audit
from tsp.models import Document, Event


class Command(BaseCommand):
    help = (
        'Write one zip of every document uploaded for an event, then with '
        '--delete-files remove the stored files and what was entered about each '
        'receipt. Document rows stay, so requests keep their history; downloads '
        'of cleared files show "no longer available".'
    )

    def add_arguments(self, parser):
        parser.add_argument('event_id', type=int)
        parser.add_argument('--output', required=True, help='Directory to write the zip to.')
        parser.add_argument('--delete-files', action='store_true',
                            help='Remove the stored files once the zip is verified.')
        parser.add_argument('--grace-days', type=int, default=60,
                            help='Refuse unless the event ended at least this many days ago.')
        parser.add_argument('--force', action='store_true', help='Ignore the grace period.')

    def handle(self, *args, event_id, output, delete_files, grace_days, force, **options):
        try:
            event = Event.objects.get(pk=event_id)
        except Event.DoesNotExist:
            raise CommandError(f'No event {event_id}.')
        if not force and event.end_date > timezone.localdate() - timedelta(days=grace_days):
            raise CommandError(
                f'{event.name} ended less than {grace_days} days ago. Use --force to override.')

        docs = list(Document.objects.filter(request__event=event)
                    .select_related('request__user').order_by('request_id', 'pk'))
        out_dir = Path(output)
        out_dir.mkdir(parents=True, exist_ok=True)
        archive = out_dir / f'event-{event.pk}-documents.zip'

        written = []
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as zf:
            manifest = io.StringIO()
            rows = csv.writer(manifest)
            rows.writerow(['request_id', 'requester', 'kind', 'original_name', 'stored_name', 'receipt_values'])
            for doc in docs:
                if not doc.file or not doc.file.storage.exists(doc.file.name):
                    self.stderr.write(f'Missing, skipped: {doc.file.name}')
                    continue
                arcname = f'{doc.request_id}/{doc.pk}_{Path(doc.original_name).name}'
                with doc.file.open('rb') as fh:
                    zf.writestr(arcname, fh.read())
                written.append(doc)
                rows.writerow(spreadsheet_safe([
                    doc.request_id, doc.request.user.get_username(), doc.kind, doc.original_name, arcname,
                    doc.label_values]))
            zf.writestr('manifest.csv', manifest.getvalue())

        with zipfile.ZipFile(archive) as zf:
            if zf.testzip() is not None or len(zf.namelist()) != len(written) + 1:
                raise CommandError(f'{archive} failed verification; nothing was deleted.')
        self.stdout.write(f'Archived {len(written)} of {len(docs)} files to {archive}')

        if delete_files:
            for doc in written:
                doc.file.delete(save=False)  # the row stays, the file goes
            Document.objects.filter(pk__in=[doc.pk for doc in written]).update(label_values='')
            audit('event.documents_archived', user=None, target=f'event {event.pk}',
                  detail=f'{len(written)} files cleared after archive')
            self.stdout.write(f'Deleted {len(written)} stored files.')
