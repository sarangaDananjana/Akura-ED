from datetime import timedelta
from unittest.mock import Mock, patch
import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from .models import Subscription, OtpChallenge, Charge, ProviderNotification
from .client import ProviderError
from .services import charge_if_due


@override_settings(IDEAMART_ENABLED=True, IDEAMART_DAILY_AMOUNT='8.00', IDEAMART_ACCOUNT_ID='',
                   IDEAMART_APP_ID='APP_TEST', IDEAMART_PASSWORD='test-password',
                   IDEAMART_APP_CODE='com.example.test', IDEAMART_CALLBACK_TOKEN='test-callback-secret', IDEAMART_CALLBACK_IPS=[])
class SubscriptionFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.calls = []
        self.user = get_user_model().objects.create_user(username='existing-student', password='test-password')
        self.patcher = patch('subscriptions.client.requests.post', side_effect=self.provider)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def provider(self, url, json, **kwargs):
        self.calls.append((url, json))
        if url.endswith('/otp/request'):
            data = {'statusCode': 'S1000', 'referenceNo': 'provider-reference'}
        elif url.endswith('/otp/verify'):
            data = {'statusCode': 'S1000', 'subscriptionStatus': 'REGISTERED', 'subscriberId': 'tel:masked-test-subscriber'}
        elif url.endswith('/direct/debit'):
            data = {'statusCode': 'S1000', 'externalTrxId': json['externalTrxId'], 'internalTrxId': 'provider-charge-id'}
        elif url.endswith('/subscription/send'):
            data = {'statusCode': 'S1000', 'subscriptionStatus': 'UNREGISTERED'}
        elif url.endswith('/getStatus'):
            data = {'statusCode': 'S1000', 'subscriptionStatus': 'REGISTERED'}
        else:
            data = {'statusCode': 'S1000', 'messageId': 'sms-test'}
        response = Mock()
        response.json.return_value = data
        return response

    def otp_request(self, **extra):
        return self.client.post('/api/subscriptions/otp/request/', {'phone_number': '0771234567', 'consent': True,
            'plan_version': 'daily-lkr-8.00-v1', 'device': 'Test phone', 'os': 'Android', **extra}, format='json')

    def verify(self, challenge, otp='123456'):
        return self.client.post('/api/subscriptions/otp/verify/', {'challenge_id': str(challenge), 'otp': otp}, format='json')

    def request_phone_login(self, phone='0771234567'):
        return self.client.post('/api/subscriptions/otp/login/request/', {'phone_number': phone}, format='json')

    def registered(self, paid=True, **extra):
        return Subscription.objects.create(user=self.user, phone_number='94771234567', subscriber_id='tel:masked-test-subscriber',
            provider_registered=True, renewal_enabled=True, consent_version='daily-lkr-8.00-v1', consented_at=timezone.now(),
            status='active' if paid else 'pending', paid_through=timezone.now() + timedelta(hours=20) if paid else None,
            next_billing_at=timezone.now() + timedelta(hours=20) if paid else timezone.now(), **extra)

    def debit_calls(self):
        return [data for url, data in self.calls if url.endswith('/direct/debit')]

    def test_code_request_does_not_charge_or_create_student(self):
        response = self.otp_request()
        self.assertEqual(response.status_code, 200)
        challenge = OtpChallenge.objects.get(pk=response.data['challenge_id'])
        self.assertEqual(challenge.provider_reference, 'provider-reference')
        self.assertEqual(challenge.subscription.phone_number, '94771234567')
        self.assertNotIn('referenceNo', response.data)
        self.assertNotIn('provider_reference', response.data)
        self.assertFalse(self.debit_calls())
        self.assertIsNone(Subscription.objects.get(phone_number='94771234567').user_id)
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_phone_entry_verifies_registration_without_activating_billing(self):
        response = self.client.post('/api/subscriptions/otp/entry/request/', {
            'phone_number': '0771234567',
            'consent': True,
            'plan_version': 'daily-lkr-8.00-v1',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['purpose'], 'login')
        self.assertNotIn('amount', response.data)
        challenge = OtpChallenge.objects.get(pk=response.data['challenge_id'])
        self.assertEqual(challenge.provider_reference, 'provider-reference')
        self.assertEqual(challenge.consent_version, '')

        result = self.verify(challenge.pk)

        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data['access'])
        self.assertEqual(result.data['subscription']['provider_subscription_status'], 'REGISTERED')
        self.assertFalse(result.data['subscription']['has_access'])
        self.assertFalse(result.data['subscription']['renewal_enabled'])
        sub = Subscription.objects.get(pk=challenge.subscription_id)
        self.assertIsNone(sub.consented_at)
        self.assertIsNone(sub.next_billing_at)
        self.assertIsNone(charge_if_due(sub.pk))
        self.assertFalse(self.debit_calls())

        # A separate, authenticated activation still needs consent and a fresh PIN.
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + result.data['access'])
        Subscription.objects.filter(pk=sub.pk).update(last_otp_requested_at=None)
        with patch('subscriptions.services.secrets.randbelow', return_value=123456):
            activation = self.otp_request()
        self.assertEqual(activation.status_code, 200, activation.data)
        self.assertEqual(activation.data['purpose'], 'subscribe')
        self.assertFalse(self.debit_calls())
        paid = self.verify(activation.data['challenge_id'])
        self.assertEqual(paid.status_code, 200, paid.data)
        self.assertTrue(paid.data['subscription']['has_access'])
        self.assertEqual(len(self.debit_calls()), 1)

    def test_verified_registration_charges_eight_and_issues_valid_session(self):
        challenge = self.otp_request().data['challenge_id']
        response = self.verify(challenge)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self.calls[1][0].endswith('/subscription/otp/verify'))
        self.assertEqual(self.calls[1][1]['referenceNo'], 'provider-reference')
        self.assertEqual(self.calls[1][1]['otp'], '123456')
        self.assertTrue(self.calls[2][0].endswith('/subscription/getStatus'))
        self.assertEqual(self.calls[2][1]['subscriberId'], 'tel:masked-test-subscriber')
        self.assertTrue(response.data['subscription']['has_access'])
        sub = Subscription.objects.get(user_id=response.data['user']['id'])
        self.assertTrue(sub.provider_registered)
        self.assertEqual(sub.provider_subscription_status, 'REGISTERED')
        self.assertEqual(sub.subscriber_id, 'tel:masked-test-subscriber')
        self.assertEqual(self.debit_calls()[0]['amount'], '8.00')
        self.assertEqual(self.debit_calls()[0]['currency'], 'LKR')
        self.assertEqual(self.debit_calls()[0]['paymentInstrument'], 'MobileAccount')
        self.assertEqual(self.debit_calls()[0]['subscriberId'], 'tel:masked-test-subscriber')
        self.assertEqual(len(self.debit_calls()[0]['externalTrxId']), 32)
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + response.data['access'])
        self.assertEqual(self.client.get('/api/users/auth/me/').status_code, 200)

    def test_accepted_pin_waits_for_registration_and_rechecks_without_another_otp(self):
        challenge = self.otp_request().data['challenge_id']
        OtpChallenge.objects.filter(pk=challenge).update(attempts=2)
        pending = {'statusCode': 'S1000', 'subscriptionStatus': 'PENDING',
                   'subscriberId': 'tel:masked-test-subscriber'}
        with patch('subscriptions.client.IdeamartClient.post', return_value=pending) as provider:
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data['code'], 'registration_pending')
        self.assertNotIn('access', response.data)
        self.assertEqual(provider.call_count, 2)
        sub = Subscription.objects.get()
        self.assertEqual(sub.subscriber_id, pending['subscriberId'])
        self.assertFalse(sub.provider_registered)
        self.assertFalse(sub.renewal_enabled)
        self.assertIsNone(sub.user_id)
        self.assertFalse(Charge.objects.exists())
        saved = OtpChallenge.objects.get(pk=challenge)
        self.assertNotEqual(saved.otp_digest, '123456')
        self.assertIsNone(saved.verified_at)

        with patch('subscriptions.client.IdeamartClient.verify_otp') as resend, \
             patch('subscriptions.client.IdeamartClient.get_status', side_effect=[
                 {'subscriptionStatus': 'PENDING'}, {'subscriptionStatus': 'REGISTERED'},
             ]) as status:
            self.assertEqual(self.verify(challenge, '123457').status_code, 429)
            self.assertEqual(self.verify(challenge).status_code, 409)
            self.assertFalse(Charge.objects.exists())
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['subscription']['has_access'])
        self.assertTrue(response.data['access'])
        self.assertEqual(status.call_count, 2)
        status.assert_called_with(pending['subscriberId'])
        resend.assert_not_called()
        self.assertEqual(self.verify(challenge).status_code, 400)
        self.assertEqual(len(self.debit_calls()), 1)

    def test_pending_charge_can_enter_the_app_without_debit(self):
        challenge = self.otp_request().data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.get_status',
                   return_value={'subscriptionStatus': 'PENDING CHARGE'}) as status:
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 200, response.data)
        state = response.data['subscription']
        self.assertTrue(response.data['access'])
        self.assertFalse(state['provider_registered'])
        self.assertEqual(state['provider_subscription_status'], 'PENDING CHARGE')
        self.assertIsNone(state['next_billing_at'])
        self.assertFalse(state['has_access'])
        self.assertFalse(Charge.objects.exists())
        status.assert_called_once_with('tel:masked-test-subscriber')
        self.assertEqual(Subscription.objects.get().provider_subscription_status, 'PENDING CHARGE')

    def test_initial_charging_pending_finishes_phone_entry_after_pin(self):
        request = self.client.post('/api/subscriptions/otp/entry/request/',
                                   {'phone_number': '0771234567'}, format='json')
        self.assertEqual(request.status_code, 200)
        status = 'INITIAL CHARGING PENDING'
        subscriber = 'tel:initial-charge-test'
        with patch('subscriptions.client.IdeamartClient.post', side_effect=[
            {'statusCode': 'S1000', 'subscriptionStatus': status, 'subscriberId': subscriber},
            {'statusCode': 'S1000', 'subscriptionStatus': status},
        ]) as post:
            result = self.verify(request.data['challenge_id'])

        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data['access'])
        sub = Subscription.objects.get(user_id=result.data['user']['id'])
        self.assertEqual(sub.provider_subscription_status, status)
        self.assertFalse(sub.provider_registered)
        self.assertFalse(sub.renewal_enabled)
        self.assertFalse(Charge.objects.exists())
        self.assertEqual(post.call_count, 2)
        post.assert_called_with('/subscription/getStatus', {'subscriberId': subscriber})

    def test_successful_pin_is_saved_if_carrier_status_lookup_fails(self):
        challenge = self.otp_request().data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.get_status',
                   side_effect=ProviderError('transport_error', uncertain=True)):
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('access', response.data)
        self.assertFalse(Charge.objects.exists())
        with patch('subscriptions.client.IdeamartClient.verify_otp') as verify:
            self.assertEqual(self.verify(challenge).status_code, 200)
        verify.assert_not_called()

    def test_registered_pin_without_subscriber_id_cannot_start_billing(self):
        challenge = self.otp_request().data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.post', return_value={
            'statusCode': 'S1000', 'subscriptionStatus': 'REGISTERED',
        }):
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['subscription']['provider_link_required'])
        self.assertFalse(response.data['subscription']['has_access'])
        self.assertFalse(Charge.objects.exists())

    def test_already_registered_response_at_verify_offers_phone_sign_in(self):
        challenge = self.otp_request().data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.post', return_value={'statusCode': 'E1351'}):
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['code'], 'already_registered_sign_in')
        self.assertNotIn('access', response.data)
        self.assertFalse(Charge.objects.exists())

    def test_client_cannot_lower_the_charge(self):
        challenge = self.otp_request(amount='0.01').data['challenge_id']
        self.verify(challenge)
        self.assertEqual(Charge.objects.get().amount, 8)

    def test_consent_is_required_before_provider_request(self):
        self.assertEqual(self.otp_request(consent=False).status_code, 400)
        self.assertEqual(self.calls, [])

    def test_unusable_provider_verification_response_is_logged_without_subscriber_id(self):
        challenge = self.otp_request().data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.post', return_value={
            'statusCode': 'S1000', 'subscriptionStatus': 'REGISTERED',
            'subscriberId': 'private-subscriber-value',
        }), self.assertLogs('subscriptions.client', 'WARNING') as logs:
            response = self.verify(challenge)

        self.assertEqual(response.status_code, 503)
        self.assertIn('subscription_status=REGISTERED valid_subscriber=False', logs.output[0])
        self.assertNotIn('private-subscriber-value', logs.output[0])
        self.assertIsNone(Subscription.objects.get().user_id)
        self.assertFalse(Charge.objects.exists())

    def test_stale_price_version_requires_new_consent(self):
        self.assertEqual(self.otp_request(plan_version='daily-lkr-6.00-v1').status_code, 409)
        self.assertEqual(self.calls, [])

    def test_public_plan_and_terms_use_the_same_daily_price(self):
        self.assertEqual(self.client.get('/api/subscriptions/plan/').data['amount'], '8.00')
        self.assertContains(self.client.get('/subscription-terms/'), 'Rs. 8 per day')

    def test_otp_from_before_price_change_cannot_register_or_charge(self):
        with override_settings(IDEAMART_DAILY_AMOUNT='6.00'):
            challenge = self.otp_request(plan_version='daily-lkr-6.00-v1').data['challenge_id']
        self.assertEqual(self.verify(challenge).status_code, 409)
        self.assertFalse(any(url.endswith('/otp/verify') for url, _ in self.calls))
        self.assertFalse(self.debit_calls())

    def test_existing_lower_price_requires_new_consent_and_preserves_paid_time(self):
        sub = self.registered()
        sub.daily_amount = '6.00'
        sub.consent_version = 'daily-lkr-6.00-v1'
        sub.save()
        self.client.force_authenticate(self.user)
        snapshot = self.client.get('/api/subscriptions/me/').data
        self.assertTrue(snapshot['has_access'])
        self.assertFalse(snapshot['renewal_enabled'])
        self.assertEqual(self.client.post('/api/subscriptions/retry-payment/').status_code, 409)
        with patch('subscriptions.services.secrets.randbelow', return_value=123456):
            request = self.otp_request()
        self.assertEqual(request.data['purpose'], 'subscribe')
        self.assertEqual(request.data['amount'], '8.00')
        self.assertEqual(self.verify(request.data['challenge_id']).status_code, 200)
        paid_through = sub.paid_through
        sub.refresh_from_db()
        self.assertEqual(sub.paid_through, paid_through)
        self.assertEqual(sub.daily_amount, 8)
        self.assertFalse(self.debit_calls())

    def test_three_wrong_codes_are_counted_and_fourth_is_blocked(self):
        challenge_id = self.otp_request().data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.verify_otp', side_effect=__import__('subscriptions.client', fromlist=['ProviderError']).ProviderError('E1850')) as verify:
            for _ in range(3):
                self.assertEqual(self.verify(challenge_id).status_code, 400)
            self.assertEqual(self.verify(challenge_id).status_code, 429)
            self.assertEqual(verify.call_count, 3)
        self.assertEqual(OtpChallenge.objects.get().attempts, 3)
        self.assertFalse(self.debit_calls())

    def test_expired_code_is_not_sent_to_provider(self):
        challenge = self.otp_request().data['challenge_id']
        OtpChallenge.objects.filter(pk=challenge).update(expires_at=timezone.now() - timedelta(seconds=1))
        response = self.verify(challenge)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(any(url.endswith('/otp/verify') for url, _ in self.calls))

    def test_used_code_cannot_trigger_another_payment(self):
        challenge = self.otp_request().data['challenge_id']
        self.verify(challenge)
        self.assertEqual(self.verify(challenge).status_code, 400)
        self.assertEqual(len(self.debit_calls()), 1)

    def test_returning_subscriber_gets_an_ideamart_sms_without_new_billing_consent(self):
        sub = self.registered(paid=False)
        with patch('subscriptions.services.secrets.randbelow', return_value=123456):
            response = self.otp_request()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['purpose'], 'login')
        challenge = OtpChallenge.objects.get(pk=response.data['challenge_id'])
        self.assertEqual(challenge.mode, OtpChallenge.Mode.LOGIN)
        self.assertNotEqual(challenge.otp_digest, '123456')
        result = self.verify(challenge.pk)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['user']['id'], self.user.pk)
        self.assertEqual([url.rsplit('/', 1)[-1] for url, _ in self.calls], ['getStatus', 'send', 'getStatus'])
        self.assertEqual(self.calls[1][1]['destinationAddresses'], [sub.subscriber_id])
        self.assertIn('123456', self.calls[1][1]['message'])
        self.assertFalse(Charge.objects.exists())

    def test_already_registered_unlinked_number_requires_an_ideamart_sms_pin(self):
        with patch('subscriptions.client.IdeamartClient.request_otp', side_effect=ProviderError('E1351')), \
             patch('subscriptions.services.secrets.randbelow', return_value=123456):
            result = self.otp_request()
        self.assertEqual(result.status_code, 200, result.data)
        self.assertNotIn('access', result.data)
        self.assertEqual(result.data['purpose'], 'login')
        self.assertEqual(self.calls[-1][1]['destinationAddresses'], ['tel:94771234567'])
        self.assertIsNone(Subscription.objects.get().user_id)
        challenge = result.data['challenge_id']
        self.assertEqual(self.verify(challenge, '111111').data['code'], 'invalid_otp')
        response = self.verify(challenge)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['created_account'])
        self.assertFalse(response.data['subscription']['has_access'])
        self.assertTrue(response.data['subscription']['provider_link_required'])
        self.assertFalse(response.data['subscription']['renewal_enabled'])
        self.assertEqual(self.verify(challenge).status_code, 400)
        self.assertFalse(Charge.objects.exists())

    def test_separate_login_reissues_jwts_for_allowed_carrier_statuses(self):
        sub = self.registered()
        for status in ('REGISTERED', 'PENDING CHARGE', 'TEMPORARY BLOCKED', 'INITIAL CHARGING PENDING'):
            with self.subTest(status=status), \
                 patch('subscriptions.services.secrets.randbelow', return_value=123456), \
                 patch('subscriptions.client.IdeamartClient.get_status',
                       return_value={'subscriptionStatus': status}) as carrier:
                Subscription.objects.filter(pk=sub.pk).update(last_otp_requested_at=None)
                self.client.credentials()
                response = self.request_phone_login()
                self.assertEqual(response.status_code, 200, response.data)
                result = self.client.post('/api/subscriptions/otp/login/verify/', {
                    'challenge_id': response.data['challenge_id'], 'otp': '123456',
                }, format='json')
                self.assertEqual(result.status_code, 200, result.data)
                self.assertTrue(result.data['subscription']['has_access'])
                self.assertEqual(result.data['subscription']['provider_subscription_status'], status)
                self.assertTrue(result.data['refresh'])
                self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + result.data['access'])
                self.assertEqual(self.client.get('/api/users/auth/me/').status_code, 200)
                self.assertEqual(carrier.call_count, 2)
                carrier.assert_called_with(sub.subscriber_id)
        self.assertFalse(Charge.objects.exists())

    def test_sign_in_does_not_send_sms_for_ineligible_or_unknown_carrier_statuses(self):
        sub = self.registered()
        cases = [
            ({'subscriptionStatus': 'PENDING'}, 409, 'registration_pending'),
            ({'subscriptionStatus': 'UNREGISTERED'}, 404, 'no_subscription'),
            ({}, 503, 'registration_check_unavailable'),
        ]
        for result, status, code in cases:
            with self.subTest(code=code), \
                 patch('subscriptions.client.IdeamartClient.get_status', return_value=result) as carrier, \
                 patch('subscriptions.client.IdeamartClient.send_login_otp') as sms:
                Subscription.objects.filter(pk=sub.pk).update(last_otp_requested_at=None)
                response = self.request_phone_login()
                self.assertEqual(response.status_code, status, response.data)
                self.assertEqual(response.data['code'], code)
                carrier.assert_called_once_with(sub.subscriber_id)
                sms.assert_not_called()
        self.assertFalse(OtpChallenge.objects.exists())

    def test_sign_in_cannot_issue_tokens_after_carrier_unregisters(self):
        sub = self.registered()
        with patch('subscriptions.services.secrets.randbelow', return_value=123456):
            response = self.request_phone_login()
        challenge = response.data['challenge_id']
        with patch('subscriptions.client.IdeamartClient.get_status', side_effect=ProviderError('E1356')):
            response = self.verify(challenge)
        self.assertEqual(response.status_code, 404, response.data)
        self.assertNotIn('access', response.data)
        self.assertIsNone(OtpChallenge.objects.get(pk=challenge).verified_at)
        sub.refresh_from_db()
        self.assertEqual(sub.provider_subscription_status, 'UNREGISTERED')
        self.assertFalse(sub.renewal_enabled)

    def test_separate_login_rejects_a_registration_otp_without_consuming_it(self):
        challenge = self.otp_request().data['challenge_id']
        payload = {'challenge_id': challenge, 'otp': '123456'}
        self.assertEqual(self.client.post('/api/subscriptions/otp/login/verify/', payload, format='json').status_code, 400)
        self.assertEqual(OtpChallenge.objects.get(pk=challenge).attempts, 0)
        self.assertFalse(self.debit_calls())

    def test_login_keeps_code_if_the_ideamart_sms_response_is_lost(self):
        with patch('subscriptions.services.secrets.randbelow', return_value=123456), \
             patch('subscriptions.client.IdeamartClient.send_login_otp',
                   side_effect=ProviderError('transport_error', uncertain=True)) as sms:
            response = self.request_phone_login()
        sms.assert_called_once_with('tel:94771234567', '123456')
        self.assertEqual(response.status_code, 202, response.data)
        self.assertTrue(response.data['delivery_pending'])
        self.assertEqual(self.verify(response.data['challenge_id']).status_code, 200)
        self.assertFalse(Charge.objects.exists())

    def test_existing_session_checks_current_carrier_status_before_entry(self):
        sub = self.registered()
        self.client.force_authenticate(self.user)
        for status, http_status in (('REGISTERED', 200), ('PENDING CHARGE', 200),
                                    ('TEMPORARY BLOCKED', 200), ('CHARGE', 200),
                                    ('PENDING', 403), ('UNREGISTERED', 403)):
            with self.subTest(status=status), patch('subscriptions.client.IdeamartClient.get_status',
                                                   return_value={'subscriptionStatus': status}) as carrier:
                response = self.client.post('/api/subscriptions/check-registration/')
                self.assertEqual(response.status_code, http_status, response.data)
                carrier.assert_called_once_with(sub.subscriber_id)
                sub.refresh_from_db()
                self.assertEqual(sub.provider_subscription_status, status)
        self.assertFalse(sub.renewal_enabled)
        self.assertFalse(self.debit_calls())

    def test_temporary_provider_failure_keeps_existing_verified_session(self):
        sub = self.registered(paid=False)
        sub.record_provider_status('TEMPORARY BLOCKED')
        sub.save()
        self.client.force_authenticate(self.user)

        with patch('subscriptions.client.IdeamartClient.get_status',
                   side_effect=ProviderError('transport_error', uncertain=True)):
            response = self.client.post('/api/subscriptions/check-registration/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['provider_subscription_status'], 'TEMPORARY BLOCKED')

    def test_timed_out_debit_is_held_and_never_retried_blindly(self):
        original = self.provider
        def timed_out(url, json, **kwargs):
            if url.endswith('/direct/debit'):
                self.calls.append((url, json)); raise requests.Timeout()
            return original(url, json, **kwargs)
        with patch('subscriptions.client.requests.post', side_effect=timed_out):
            response = self.verify(self.otp_request().data['challenge_id'])
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.data['subscription']['has_access'])
            sub = Subscription.objects.get()
            charge_if_due(sub.pk, explicit_retry=True)
        self.assertEqual(Charge.objects.get().status, 'unknown')
        self.assertEqual(len(self.debit_calls()), 1)

    def test_success_with_wrong_transaction_reference_does_not_unlock(self):
        sub = self.registered(paid=False)
        with patch('subscriptions.client.IdeamartClient.debit', return_value={'statusCode': 'S1000', 'externalTrxId': 'wrong', 'internalTrxId': 'test'}):
            charge_if_due(sub.pk)
        sub.refresh_from_db()
        self.assertFalse(sub.has_access)
        self.assertEqual(Charge.objects.get().status, 'unknown')

    def test_definitive_decline_does_not_unlock(self):
        sub = self.registered(paid=False)
        with patch('subscriptions.client.IdeamartClient.debit', return_value={'statusCode': 'E1341', 'statusDetail': 'Rejected'}):
            charge_if_due(sub.pk)
        sub.refresh_from_db()
        self.assertFalse(sub.has_access)
        self.assertEqual(Charge.objects.get().status, 'failed')

    def test_already_completed_response_holds_debit_even_if_next_billing_date_changes(self):
        sub = self.registered(paid=False)
        with patch('subscriptions.client.IdeamartClient.debit', return_value={'statusCode': 'E1379'}) as debit:
            charge = charge_if_due(sub.pk)
            self.assertEqual(charge.status, 'unknown')
            Subscription.objects.filter(pk=sub.pk).update(next_billing_at=timezone.now())
            self.assertEqual(charge_if_due(sub.pk, explicit_retry=True).pk, charge.pk)
            debit.assert_called_once()

    def test_sms_send_failure_for_the_destination_creates_no_challenge(self):
        sub = self.registered()
        sub.renewal_enabled = False
        sub.save(update_fields=['renewal_enabled'])
        self.client.force_authenticate(self.user)
        with patch('subscriptions.client.IdeamartClient.post', return_value={
            'statusCode': 'S1000',
            'destinationResponses': [{'address': sub.subscriber_id, 'statusCode': 'E1332'}],
        }):
            self.assertEqual(self.otp_request().status_code, 503)
        self.assertFalse(OtpChallenge.objects.exists())

    def test_only_one_payment_for_a_due_period(self):
        sub = self.registered(paid=False)
        charge_if_due(sub.pk)
        charge_if_due(sub.pk)
        self.assertEqual(Charge.objects.count(), 1)
        self.assertEqual(len(self.debit_calls()), 1)

    def test_cancel_preserves_paid_time_and_stops_renewal(self):
        sub = self.registered()
        previous = sub.paid_through
        self.client.force_authenticate(self.user)
        response = self.client.post('/api/subscriptions/cancel/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['has_access'])
        sub.refresh_from_db()
        self.assertFalse(sub.renewal_enabled)
        self.assertFalse(sub.provider_registered)
        self.assertEqual(sub.provider_subscription_status, 'UNREGISTERED')
        self.assertEqual(sub.paid_through, previous)
        self.assertIsNone(sub.next_billing_at)
        url, payload = self.calls[-1]
        self.assertTrue(url.endswith('/subscription/send'))
        self.assertEqual(payload['subscriberId'], sub.subscriber_id)
        self.assertEqual(payload['version'], '1.0')
        self.assertEqual(payload['action'], '0')

    def test_pending_charge_can_unregister_through_the_same_endpoint(self):
        sub = self.registered(paid=False)
        sub.record_provider_status('PENDING CHARGE')
        sub.save()
        self.client.force_authenticate(self.user)

        response = self.client.post('/api/subscriptions/cancel/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['provider_subscription_status'], 'UNREGISTERED')
        self.assertEqual(self.calls[-1][1]['subscriberId'], sub.subscriber_id)
        self.assertEqual(self.calls[-1][1]['action'], '0')
        self.assertFalse(self.debit_calls())

    def test_cancel_uses_verified_phone_without_provider_id(self):
        Subscription.objects.create(
            user=self.user, phone_number='94771234567', provider_registered=True,
        )
        self.client.force_authenticate(self.user)

        response = self.client.post('/api/subscriptions/cancel/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'cancelled')
        self.assertFalse(response.data['provider_registered'])
        url, payload = self.calls[-1]
        self.assertTrue(url.endswith('/subscription/send'))
        self.assertEqual(payload['action'], '0')
        self.assertEqual(payload['subscriberId'], 'tel:94771234567')
        self.assertFalse(self.debit_calls())

    def test_cancel_checks_provider_status_when_missing_from_success_response(self):
        sub = self.registered()
        self.client.force_authenticate(self.user)
        with patch('subscriptions.client.IdeamartClient.post', side_effect=[
            {'statusCode': 'S1000'},
            {'statusCode': 'S1000', 'subscriptionStatus': 'UNREGISTERED'},
        ]) as post:
            response = self.client.post('/api/subscriptions/cancel/')

        self.assertEqual(response.data['status'], 'cancelled')
        post.assert_called_with('/subscription/getStatus', {'subscriberId': sub.subscriber_id})

    def test_web_account_deletion_also_stops_daily_renewal(self):
        sub = self.registered()
        response = self.client.post('/delete-account/', {'username': self.user.username, 'password': 'test-password'})
        self.assertEqual(response.status_code, 200)
        sub.refresh_from_db()
        self.assertIsNone(sub.user_id)
        self.assertFalse(sub.renewal_enabled)
        self.assertFalse(sub.provider_registered)
        self.assertIsNone(sub.next_billing_at)

    def test_failed_provider_cancellation_still_stops_app_charges(self):
        from .client import ProviderError
        sub = self.registered(paid=False)
        self.client.force_authenticate(self.user)
        with patch('subscriptions.client.IdeamartClient.unsubscribe', side_effect=ProviderError('timeout', uncertain=True)):
            self.client.post('/api/subscriptions/cancel/')
        sub.refresh_from_db()
        self.assertEqual(sub.status, 'cancel_pending')
        self.assertFalse(sub.renewal_enabled)
        charge_if_due(sub.pk)
        self.assertFalse(self.debit_calls())

    def test_resume_keeps_existing_paid_period_without_extra_charge(self):
        sub = self.registered()
        sub.renewal_enabled = False; sub.provider_registered = False; sub.next_billing_at = None; sub.status = 'cancelled'; sub.save()
        with patch('subscriptions.client.IdeamartClient.get_status', return_value={'subscriptionStatus': 'UNREGISTERED'}):
            request = self.otp_request()
        self.assertEqual(request.status_code, 200, request.data)
        response = self.verify(request.data['challenge_id'])
        self.assertEqual(response.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.next_billing_at, sub.paid_through)
        self.assertFalse(self.debit_calls())

    def callback(self, **extra):
        return self.client.post('/api/subscriptions/provider/notifications/test-callback-secret/', {
            'applicationId': 'APP_TEST', 'subscriberId': 'tel:masked-test-subscriber', 'status': 'UNREGISTERED',
            'timeStamp': '', **extra}, format='json')

    def test_forged_callback_is_rejected(self):
        self.registered()
        self.assertEqual(self.client.post('/api/subscriptions/provider/notifications/wrong/', {}, format='json').status_code, 403)
        self.assertEqual(self.callback(applicationId='WRONG').status_code, 403)
        self.assertEqual(ProviderNotification.objects.count(), 0)

    def test_charge_notification_alone_does_not_prove_payment(self):
        sub = self.registered(paid=False)
        self.assertEqual(self.callback(status='CHARGE').status_code, 200)
        self.assertEqual(self.callback(status='INITIAL CHARGING PENDING').status_code, 200)
        sub.refresh_from_db()
        self.assertFalse(sub.has_access)

    def test_external_optout_is_idempotent_and_preserves_paid_access(self):
        sub = self.registered()
        self.callback(); self.callback()
        sub.refresh_from_db()
        self.assertFalse(sub.renewal_enabled)
        self.assertTrue(sub.has_access)
        self.assertEqual(ProviderNotification.objects.count(), 1)

    def test_registered_callback_never_reenables_cancelled_renewal(self):
        sub = self.registered(paid=False)
        sub.renewal_enabled = False; sub.status = 'cancelled'; sub.save()
        self.callback(status='REGISTERED')
        sub.refresh_from_db()
        self.assertFalse(sub.renewal_enabled)
        self.assertFalse(sub.has_access)

    def test_profile_cannot_grant_paid_access_or_staff_privileges(self):
        self.client.force_authenticate(self.user)
        self.client.patch('/api/users/auth/me/', {'role': 'admin', 'is_staff': True, 'is_premium': True, 'is_active': False}, format='json')
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, 'student')
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_premium)
        self.assertTrue(self.user.is_active)
        response = self.client.get('/api/learning/mcqs/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    @override_settings(IDEAMART_ENABLED=False)
    def test_placeholder_setup_fails_closed_without_provider_calls(self):
        self.assertEqual(self.otp_request().status_code, 503)
        self.assertFalse(self.calls)
