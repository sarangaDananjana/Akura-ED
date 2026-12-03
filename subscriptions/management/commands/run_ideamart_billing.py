import time
from django.core.management import call_command
from django.core.management.base import BaseCommand
from subscriptions.client import BillingUnavailable


class Command(BaseCommand):
    help = 'Run the daily billing scheduler as a dedicated service. All debits remain idempotent.'

    def add_arguments(self, parser):
        parser.add_argument('--interval', type=int, default=300)

    def handle(self, *args, **options):
        interval = max(60, options['interval'])
        while True:
            try:
                call_command('process_ideamart_billing')
            except BillingUnavailable:
                self.stdout.write('Billing is disabled or awaiting provider configuration.')
            except Exception:
                self.stderr.write('Billing cycle failed. Existing transaction records will prevent duplicate debits on restart.')
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                return
