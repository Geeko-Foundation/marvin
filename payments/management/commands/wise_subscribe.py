"""Subscribe Marvin's webhook endpoint to the Wise events it acts on."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from payments.gateways.wise_api import WiseApiError, get_wise_client
from payments.gateways.wise_webhooks import EVENTS, NAME_PREFIX, SCHEMA_VERSION, Subscriptions, check_url


class Command(BaseCommand):
    help = (
        'Subscribe the Wise webhook endpoint to the events Marvin acts on. Shows what it would do '
        'and changes nothing at Wise unless you pass --apply. Safe to repeat: existing ones are skipped.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--url', help='Public HTTPS address of the endpoint. Default: SITE_BASE_URL + the webhook path.')
        parser.add_argument('--apply', action='store_true', help='Create the missing subscriptions at Wise.')
        parser.add_argument('--list', action='store_true', help='Only list the profile\'s subscriptions at Wise.')
        parser.add_argument('--delete', metavar='ID', action='append', default=[],
                            help='Delete a subscription by its id (repeatable). Needs --apply.')

    def handle(self, *args, **options):
        client = get_wise_client()
        subs = Subscriptions(client)
        try:
            profile = client.resolve_profile_id()
        except WiseApiError as exc:
            raise CommandError(f'Could not reach the Wise profile: {exc}')
        self.stdout.write(f'Wise {client.mode_label}, profile {profile}')
        if client.sandbox is False and not options['apply']:
            self.stdout.write('LIVE account: nothing is changed without --apply.')

        try:
            if options['list'] or options['delete']:
                return self._list_or_delete(subs, options)
            url = options['url'] or settings.SITE_BASE_URL.rstrip('/') + reverse('payments:wise_webhook')
            try:
                check_url(url)
            except ValueError as exc:
                raise CommandError(str(exc) + ' Pass --url with the public address.')
            if not settings.WISE_WEBHOOK_PUBLIC_KEY:
                self.stdout.write(self.style.WARNING(
                    'WISE_WEBHOOK_PUBLIC_KEY is not set: Marvin will refuse every notification (503) '
                    'until it is. Copy the key for this environment from Wise\'s event-handling page.'))
            self.stdout.write(f'Endpoint: {url}   (schema {SCHEMA_VERSION})')
            plan = subs.plan(url)
            for event, what, found in plan:
                if what == 'exists':
                    self.stdout.write(f'  exists   {event}  (id {found.get("id")})')
                    continue
                if not options['apply']:
                    self.stdout.write(f'  would create  {event}')
                    continue
                made = subs.create(event, url)
                self.stdout.write(self.style.SUCCESS(f'  created  {event}  (id {made.get("id")})'))
            if not options['apply'] and any(w == 'create' for _, w, _ in plan):
                self.stdout.write('Dry run. Run again with --apply to create them. Wise sends a test '
                                  'notification to the address as each is created.')
        except WiseApiError as exc:
            raise CommandError(
                f'Wise refused: {exc} (HTTP {exc.status_code or "none"}). Nothing further was attempted. '
                'If this is a permissions error, the token may not be allowed to manage subscriptions: '
                'create them in the Wise Developer Hub instead.')

    def _list_or_delete(self, subs, options):
        if options['delete']:
            if not options['apply']:
                raise CommandError('--delete needs --apply.')
            for sub_id in options['delete']:
                subs.delete(sub_id)
                self.stdout.write(self.style.SUCCESS(f'  deleted  {sub_id}'))
            return
        found = subs.existing()
        for s in found:
            mark = '' if str(s.get('name', '')).startswith(NAME_PREFIX) else '   (not made by Marvin)'
            self.stdout.write(f'  {s.get("id")}  {s.get("trigger_on")}  {(s.get("delivery") or {}).get("url")}{mark}')
        if not found:
            self.stdout.write('  no subscriptions')
        self.stdout.write(f'Marvin needs: {", ".join(EVENTS)}')
