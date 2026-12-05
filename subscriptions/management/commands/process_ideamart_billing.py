from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone
from datetime import timedelta
from subscriptions.client import IdeamartClient, current_plan
from subscriptions.models import Subscription, Charge
from subscriptions.services import charge_if_due, cancel_subscription


class Command(BaseCommand):
    help = 'Process due daily charges and retry pending provider cancellations. Run every five minutes.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)

    def handle(self, *args, **options):
        IdeamartClient().ensure_configured()
        plan = current_plan()
        limit = max(1, min(options['limit'], 1000))
        now = timezone.now()
        stale = Charge.objects.filter(status=Charge.Status.PENDING,
                                       created_at__lt=now - timedelta(minutes=10))
        stale.update(status=Charge.Status.UNKNOWN,
                     provider_status_detail='Worker stopped before confirmation; reconcile with provider.')

        # A failed opt-out updates this timestamp, so later cancellations get a turn.
        pending = Subscription.objects.filter(
            status=Subscription.Status.CANCEL_PENDING, renewal_enabled=False,
        ).exclude(subscriber_id='').order_by('updated_at', 'pk')
        for subscription_id in pending.values_list('pk', flat=True)[:limit]:
            cancel_subscription(subscription_id)

        subscription_charges = Charge.objects.filter(subscription_id=OuterRef('pk'))
        detached_unresolved = Charge.objects.filter(
            subscription__isnull=True, subscriber_id=OuterRef('subscriber_id'),
            status__in=(Charge.Status.PENDING, Charge.Status.UNKNOWN),
        )
        latest_attempt = subscription_charges.filter(
            period_start=OuterRef('next_billing_at'),
        ).order_by('-attempt')
        # Filter before limiting: held payments and retry cooldowns must not occupy
        # the batch and prevent other subscribers from receiving their renewal.
        due = Subscription.objects.filter(
            renewal_enabled=True, provider_registered=True,
            next_billing_at__lte=now, user__is_active=True,
            consent_version=plan['version'], daily_amount=plan['amount'],
        ).exclude(subscriber_id='').filter(
            Q(paid_through__isnull=True) | Q(paid_through__lte=now),
            ~Exists(subscription_charges.filter(status__in=(Charge.Status.PENDING, Charge.Status.UNKNOWN))),
            ~Exists(detached_unresolved),
        ).annotate(
            latest_status=Subquery(latest_attempt.values('status')[:1]),
            latest_retry_after=Subquery(latest_attempt.values('retry_after')[:1]),
        ).filter(
            Q(latest_status__isnull=True)
            | Q(latest_status=Charge.Status.FAILED, latest_retry_after__isnull=True)
            | Q(latest_status=Charge.Status.FAILED, latest_retry_after__lte=now),
        ).order_by('next_billing_at', 'pk')
        counts = {}
        for subscription_id in due.values_list('pk', flat=True)[:limit]:
            charge = charge_if_due(subscription_id)
            if charge:
                counts[charge.status] = counts.get(charge.status, 0) + 1
        self.stdout.write(f'Billing outcomes: {counts}. Unknown transactions require reconciliation, never automatic retry.')
