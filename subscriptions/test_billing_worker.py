from datetime import timedelta
from io import StringIO
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from .client import ProviderError
from .models import Charge, Subscription


@override_settings(
    IDEAMART_ENABLED=True,
    IDEAMART_DAILY_AMOUNT='8.00',
    IDEAMART_APP_ID='APP_TEST',
    IDEAMART_PASSWORD='test-password',
    IDEAMART_APP_CODE='com.example.test',
    IDEAMART_CALLBACK_TOKEN='test-callback-secret',
)
class BillingWorkerTests(TestCase):
    def setUp(self):
        self.debits = []
        self.cancellations = []
        provider = patch('subscriptions.client.requests.post', side_effect=self.provider)
        provider.start()
        self.addCleanup(provider.stop)

    def provider(self, url, json, **kwargs):
        response = Mock()
        if url.endswith('/direct/debit'):
            self.debits.append(json)
            response.json.return_value = {
                'statusCode': 'S1000',
                'externalTrxId': json['externalTrxId'],
                'internalTrxId': 'confirmed-' + json['externalTrxId'],
            }
        elif url.endswith('/subscription/send'):
            self.cancellations.append(json['subscriberId'])
            response.json.return_value = {
                'statusCode': 'S1000',
                'subscriptionStatus': 'UNREGISTERED',
            }
        else:
            raise AssertionError('Unexpected provider request: ' + url)
        return response

    def subscription(self, index, **extra):
        user = get_user_model().objects.create_user(username=f'worker-student-{index}')
        return Subscription.objects.create(
            user=user,
            phone_number=f'9477{index:07d}',
            subscriber_id=f'tel:worker-subscriber-{index}',
            provider_registered=True,
            renewal_enabled=True,
            consent_version='daily-lkr-8.00-v1',
            consented_at=timezone.now() - timedelta(days=1),
            next_billing_at=timezone.now() - timedelta(hours=1),
            **extra,
        )

    def charge(self, subscription, status, **extra):
        return Charge.objects.create(
            subscription=subscription,
            period_start=subscription.next_billing_at,
            amount=subscription.daily_amount,
            status=status,
            **extra,
        )

    def run_worker(self):
        call_command('process_ideamart_billing', limit=1, stdout=StringIO())

    def test_pending_unknown_and_confirmed_payments_do_not_block_other_renewals(self):
        for index, status in enumerate(('pending', 'unknown', 'succeeded'), start=1):
            with self.subTest(status=status):
                blocked = self.subscription(index * 2)
                self.charge(blocked, status)
                ready = self.subscription(index * 2 + 1)

                self.run_worker()

                ready.refresh_from_db()
                self.assertTrue(ready.has_access)
                self.assertEqual(self.debits[-1]['subscriberId'], ready.subscriber_id)
                self.assertEqual(blocked.charges.count(), 1)

    def test_latest_failed_attempt_in_backoff_does_not_block_another_subscriber(self):
        blocked = self.subscription(1)
        self.charge(blocked, 'failed', attempt=1, retry_after=timezone.now() - timedelta(minutes=1))
        self.charge(blocked, 'failed', attempt=2, retry_after=timezone.now() + timedelta(hours=1))
        ready = self.subscription(2)

        self.run_worker()

        ready.refresh_from_db()
        self.assertTrue(ready.has_access)
        self.assertEqual([debit['subscriberId'] for debit in self.debits], [ready.subscriber_id])
        self.assertEqual(blocked.charges.count(), 2)

    def test_due_failed_payment_retries_with_a_new_transaction_reference(self):
        ready = self.subscription(1)
        failed = self.charge(ready, 'failed', retry_after=timezone.now() - timedelta(minutes=1))

        self.run_worker()

        ready.refresh_from_db()
        self.assertTrue(ready.has_access)
        retry = ready.charges.get(attempt=2)
        self.assertEqual(retry.status, 'succeeded')
        self.assertNotEqual(retry.external_transaction_id, failed.external_transaction_id)
        self.assertEqual(len(self.debits), 1)
        self.assertEqual(self.debits[0]['amount'], '8.00')

    def test_old_price_does_not_renew_or_consume_the_due_batch(self):
        old_plan = self.subscription(1, daily_amount='6.00')
        Subscription.objects.filter(pk=old_plan.pk).update(consent_version='daily-lkr-6.00-v1')
        ready = self.subscription(2)

        self.run_worker()

        self.assertFalse(old_plan.charges.exists())
        self.assertEqual([debit['subscriberId'] for debit in self.debits], [ready.subscriber_id])

    def test_paid_access_does_not_consume_the_due_batch(self):
        paid = self.subscription(1, paid_through=timezone.now() + timedelta(hours=1))
        ready = self.subscription(2)

        self.run_worker()

        ready.refresh_from_db()
        self.assertTrue(ready.has_access)
        self.assertFalse(paid.charges.exists())
        self.assertEqual([debit['subscriberId'] for debit in self.debits], [ready.subscriber_id])

    def test_stale_payment_is_held_for_reconciliation_and_other_renewals_continue(self):
        blocked = self.subscription(1)
        stale = self.charge(blocked, 'pending')
        Charge.objects.filter(pk=stale.pk).update(created_at=timezone.now() - timedelta(minutes=11))
        ready = self.subscription(2)

        self.run_worker()

        stale.refresh_from_db()
        ready.refresh_from_db()
        self.assertEqual(stale.status, 'unknown')
        self.assertTrue(ready.has_access)
        self.assertEqual([debit['subscriberId'] for debit in self.debits], [ready.subscriber_id])

    def test_failed_network_cancellations_take_turns_across_worker_batches(self):
        first = self.subscription(1)
        second = self.subscription(2)
        Subscription.objects.filter(pk__in=[first.pk, second.pk]).update(
            renewal_enabled=False, status='cancel_pending', next_billing_at=None,
        )
        with patch('subscriptions.client.IdeamartClient.unsubscribe',
                   side_effect=ProviderError('transport_error', uncertain=True)) as unsubscribe:
            self.run_worker()
            self.run_worker()

        self.assertEqual(
            [call.args[0] for call in unsubscribe.call_args_list],
            [first.subscriber_id, second.subscriber_id],
        )
        self.assertFalse(self.debits)

    def test_worker_can_confirm_cancellation_without_provider_id(self):
        sub = self.subscription(1)
        Subscription.objects.filter(pk=sub.pk).update(
            subscriber_id='', status='cancel_pending',
            renewal_enabled=False, next_billing_at=None,
        )
        with patch('subscriptions.client.IdeamartClient.post',
                   return_value={'statusCode': 'E1356'}) as post:
            self.run_worker()

        post.assert_called_once_with('/subscription/send', {
            'version': '1.0', 'action': '0', 'subscriberId': f'tel:{sub.phone_number}',
        })
        sub.refresh_from_db()
        self.assertEqual(sub.status, 'cancelled')
        self.assertFalse(sub.provider_registered)
