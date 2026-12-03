from django.core.management.base import BaseCommand, CommandError
from subscriptions.models import Charge
from subscriptions.services import complete_charge


class Command(BaseCommand):
    help = 'Record a provider-confirmed outcome for an uncertain charge; never calls the debit API.'

    def add_arguments(self, parser):
        parser.add_argument('--external-id', required=True)
        parser.add_argument('--outcome', choices=['succeeded', 'failed'], required=True)
        parser.add_argument('--internal-id', default='')
        parser.add_argument('--evidence', required=True)

    def handle(self, *args, **options):
        if options['outcome'] == 'succeeded' and not options['internal_id']:
            raise CommandError('A successful outcome requires the provider internal transaction ID.')
        try:
            charge = Charge.objects.get(external_transaction_id=options['external_id'])
        except Charge.DoesNotExist:
            raise CommandError('Transaction not found.')
        if charge.status not in (Charge.Status.UNKNOWN, Charge.Status.PENDING):
            raise CommandError('Only uncertain transactions can be reconciled.')
        complete_charge(charge.pk, options['outcome'], 'reconciled', internal_id=options['internal_id'],
                        evidence=options['evidence'])
        self.stdout.write('Provider outcome recorded. No new debit request was sent.')
