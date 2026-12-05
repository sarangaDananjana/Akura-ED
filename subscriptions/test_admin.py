from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Charge, IdeamartEvent, OtpChallenge, Subscription
from .services import charge_if_due
from .webhooks import process_events


class SubscriptionAdminDeletionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(username='subscription-admin')
        cls.student = get_user_model().objects.create_user(username='subscription-student')
        cls.subscription = Subscription.objects.create(
            phone_number='94771234567',
            subscriber_id='tel:masked-admin-test',
            user=cls.student,
            provider_registered=True,
            renewal_enabled=True,
            consent_version='daily-lkr-8.00-v1',
        )
        cls.charge = Charge.objects.create(
            subscription=cls.subscription,
            billed_user=cls.student,
            subscriber_id=cls.subscription.subscriber_id,
            period_start=timezone.now(),
            amount='8.00',
            status=Charge.Status.SUCCEEDED,
            completed_at=timezone.now() - timedelta(hours=4),
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def delete_subscription(self):
        return self.client.post(
            reverse('admin:subscriptions_subscription_delete', args=[self.subscription.pk]),
            {'post': 'yes'},
        )

    def test_single_delete_keeps_the_charge_and_student(self):
        challenge = OtpChallenge.objects.create(
            subscription=self.subscription,
            consent_version='daily-lkr-8.00-v1',
            consent_amount='8.00',
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        with patch('subscriptions.client.IdeamartClient.unsubscribe') as unsubscribe:
            response = self.delete_subscription()
            unsubscribe.assert_not_called()
        self.assertRedirects(response, reverse('admin:subscriptions_subscription_changelist'))
        self.assertFalse(Subscription.objects.filter(pk=self.subscription.pk).exists())
        self.assertFalse(OtpChallenge.objects.filter(pk=challenge.pk).exists())
        self.assertTrue(get_user_model().objects.filter(pk=self.student.pk).exists())
        self.charge.refresh_from_db()
        self.assertIsNone(self.charge.subscription_id)
        self.assertEqual(self.charge.billed_user_id, self.student.pk)
        self.assertEqual(self.charge.subscriber_id, self.subscription.subscriber_id)
        student_client = APIClient()
        student_client.force_authenticate(self.student)
        history = student_client.get(reverse('subscription-history')).json()
        self.assertEqual([item['id'] for item in history], [self.charge.pk])

    def test_bulk_delete_removes_charged_and_uncharged_subscriptions(self):
        unverified = Subscription.objects.create(phone_number='94771234568')
        url = reverse('admin:subscriptions_subscription_changelist')
        response = self.client.post(url, {
            'action': 'delete_selected',
            '_selected_action': [self.subscription.pk, unverified.pk],
            'post': 'yes',
        })
        self.assertRedirects(response, url)
        self.assertFalse(Subscription.objects.exists())
        self.charge.refresh_from_db()
        self.assertIsNone(self.charge.subscription_id)

    def test_recreated_subscription_can_receive_a_late_payment_without_a_second_debit(self):
        Charge.objects.filter(pk=self.charge.pk).update(status=Charge.Status.PENDING, completed_at=None)
        self.assertEqual(self.delete_subscription().status_code, 302)
        sub = Subscription.objects.create(
            phone_number=self.subscription.phone_number,
            subscriber_id=self.subscription.subscriber_id,
            user=self.student,
            provider_registered=True,
            renewal_enabled=True,
            consent_version='daily-lkr-8.00-v1',
        )
        with patch('subscriptions.client.IdeamartClient.ensure_configured'), \
             patch('subscriptions.client.IdeamartClient.debit') as debit:
            self.assertEqual(charge_if_due(sub.pk).pk, self.charge.pk)
            sub.refresh_from_db()
            self.assertFalse(sub.has_access)

            event = IdeamartEvent.objects.create(
                kind='charging',
                fingerprint='late-admin-delete-payment',
                subscriber_id=self.charge.subscriber_id,
                payload={
                    'externalTrxId': self.charge.external_transaction_id,
                    'internalTrxId': 'network-payment',
                    'statusCode': 'S1000',
                },
            )
            self.assertEqual(process_events(), 1)
            event.refresh_from_db()
            self.assertEqual(event.state, 'processed')
            self.assertEqual(charge_if_due(sub.pk).pk, self.charge.pk)
            debit.assert_not_called()

        sub.refresh_from_db()
        self.charge.refresh_from_db()
        self.assertTrue(sub.has_access)
        self.assertEqual(sub.paid_through, self.charge.completed_at + timedelta(days=1))
        self.assertIsNone(self.charge.subscription_id)
