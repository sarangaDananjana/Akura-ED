from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from django.core.cache import cache
from .models import Subscription, Charge


class PaymentAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username='payment-check-student')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.sub = Subscription.objects.create(user=self.user, phone_number='94771234567',
            subscriber_id='tel:payment-check-user', provider_registered=True, renewal_enabled=True,
            status='past_due', paid_through=timezone.now() - timedelta(seconds=1))

    def check(self, status):
        with patch('subscriptions.client.IdeamartClient.get_status', return_value={
            'statusCode': 'S1000', 'subscriptionStatus': status}), \
             patch('subscriptions.client.IdeamartClient.debit') as debit:
            result = self.client.post('/api/subscriptions/check-payment/')
            debit.assert_not_called()
        return result

    def test_registered_and_charge_status_do_not_prove_daily_payment(self):
        for status in ('REGISTERED', 'CHARGE', 'PENDING', 'INITIAL CHARGING PENDING'):
            with self.subTest(status=status):
                result = self.check(status)
                self.assertEqual(result.status_code, 200)
                self.assertFalse(result.data['has_access'])
                self.assertEqual(result.data['provider_subscription_status'], status)
        self.assertEqual(Charge.objects.count(), 0)

    def test_paid_period_remains_available_after_stopping_renewal(self):
        self.sub.paid_through = timezone.now() + timedelta(hours=6)
        self.sub.save()
        result = self.check('UNREGISTERED')
        self.assertTrue(result.data['has_access'])
        self.assertFalse(result.data['renewal_enabled'])
        self.assertFalse(result.data['provider_registered'])

    def test_unpaid_unregistered_user_must_subscribe_again(self):
        result = self.check('UNREGISTERED')
        self.assertFalse(result.data['has_access'])
        self.assertFalse(result.data['renewal_enabled'])
        self.assertEqual(result.data['status'], 'cancelled')

    def test_invalid_status_cannot_be_reported_as_verified(self):
        result = self.check('invalid')
        self.assertEqual(result.status_code, 503)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.has_access)

    def test_free_surfaces_remain_available_but_premium_teacher_features_are_locked(self):
        endpoints = ('dashboard/', 'leaderboard/', 'garden/', 'flashcards/', 'mcqs/',
                     'student-questions/', 'api/flashcards/sync', 'api/quiz/scores')
        for endpoint in endpoints:
            with self.subTest(endpoint=endpoint):
                result = self.client.get('/api/learning/' + endpoint)
                self.assertEqual(result.status_code, 403 if endpoint == 'student-questions/' else 200)
        self.sub.paid_through = timezone.now() + timedelta(hours=24)
        self.sub.save()
        for endpoint in ('dashboard/', 'leaderboard/', 'garden/'):
            self.assertEqual(self.client.get('/api/learning/' + endpoint).status_code, 200)

    def test_no_subscription_has_no_access_and_checker_needs_authentication(self):
        self.sub.delete()
        self.user.refresh_from_db()
        self.assertFalse(self.client.post('/api/subscriptions/check-payment/').data['has_access'])
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post('/api/subscriptions/check-payment/').status_code, 401)
