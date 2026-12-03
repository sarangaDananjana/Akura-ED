import time
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from subscriptions.webhooks import process_events


class Command(BaseCommand):
    help = 'Process the durable callback inbox; --watch runs the persistent worker.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')
        parser.add_argument('--interval', type=float, default=2)
        parser.add_argument('--limit', type=int, default=100)

    def handle(self, *args, **options):
        if options['interval'] <= 0 or options['limit'] <= 0:
            from django.core.management.base import CommandError
            raise CommandError('Interval and limit must be positive.')
        while True:
            close_old_connections()
            count = process_events(options['limit'])
            if count or not options['watch']:
                self.stdout.write(f'Processed {count} Ideamart events.')
            if not options['watch']:
                return
            time.sleep(options['interval'])
