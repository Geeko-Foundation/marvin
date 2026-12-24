from django.conf import settings
from django.core.management.base import BaseCommand

from tsp.services.agreement import make_self_signed


class Command(BaseCommand):
    help = ('Make the key and self-signed certificate that seal signed agreements, '
            'as two lines to paste into .env. Nothing is saved.')

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=3650, help='How long the certificate lasts.')

    def handle(self, *args, **options):
        key, cert = make_self_signed(settings.BRAND_ORG_NAME, options['days'])
        self.stdout.write(f"AGREEMENT_SIGNING_KEY={key.strip().replace(chr(10), '\\n')}")
        self.stdout.write(f"AGREEMENT_SIGNING_CERT={cert.strip().replace(chr(10), '\\n')}")
