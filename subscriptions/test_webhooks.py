from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from .models import Charge, IdeamartEvent, Subscription
from .webhooks import ACK, process_events


@override_settings(IDEAMART_APP_ID='APP_TEST', IDEAMART_CALLBACK_TOKEN='callback-secret', IDEAMART_CALLBACK_IPS=[], IDEAMART_SMS_KEYWORD='PODDA')
class WebhookTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(username='callback-student')
        self.sub = Subscription.objects.create(user=self.user, phone_number='94771234567', subscriber_id='tel:opaque-Hash_XyZ',
            provider_registered=True, renewal_enabled=True, status='pending')

    def send(self, kind, **fields):
        payload = {'applicationId': 'APP_TEST', 'subscriberId': self.sub.subscriber_id, **fields}
        if kind == 'sms-mo':
            payload['sourceAddress'] = payload.pop('subscriberId')
        return self.client.post(f'/webhooks/ideamart/{kind}?token=callback-secret', payload, format='json')

    def charge(self, status='unknown'):
        return Charge.objects.create(subscription=self.sub, period_start=timezone.now(), amount='6.00', status=status)

    def test_all_routes_ack_before_business_work_and_accept_optional_nulls(self):
        with patch('subscriptions.webhooks.complete_charge') as complete:
            for kind, fields in [('sms-mo', {'message': ' PODDA hello ', 'requestId': 'mo-1', 'encoding': None}),
                                 ('charging', {'externalTrxId': 'external', 'internalTrxId': 'gateway', 'statusCode': 'S1000'}),
                                 ('subscription', {'status': 'UNREGISTERED', 'frequency': None, 'timeStamp': '20130402025896'})]:
                response = self.send(kind, extraField=None, **fields)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), ACK)
            complete.assert_not_called()
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.renewal_enabled)
        self.assertEqual(IdeamartEvent.objects.filter(state='pending').count(), 3)

    def test_retry_ids_deduplicate_despite_extra_fields(self):
        self.send('sms-mo', message='hello', requestId='same')
        self.send('sms-mo', message='hello', requestId='same', extra='retry')
        self.send('subscription', status='REGISTERED', timeStamp='20261119100000')
        self.send('subscription', status='REGISTERED', timeStamp='20261119100000', extra='retry')
        self.assertEqual(IdeamartEvent.objects.count(), 2)

    def test_documented_sms_payload_without_application_id_deduplicates(self):
        fields = {'message': 'hello', 'requestId': 'documented-sms'}
        response = self.send('sms-mo', applicationId=None, **fields)
        self.assertEqual(response.json(), ACK)
        self.send('sms-mo', **fields)
        self.assertEqual(IdeamartEvent.objects.count(), 1)

    def test_opaque_identifier_is_retained_exactly(self):
        self.send('sms-mo', message='hello', requestId='opaque')
        event = IdeamartEvent.objects.get()
        self.assertEqual(event.subscriber_id, self.sub.subscriber_id)
        self.assertEqual(event.payload['sourceAddress'], self.sub.subscriber_id)

    def test_forged_credentials_and_wrong_application_rejected(self):
        response = self.client.post('/webhooks/ideamart/subscription?token=wrong', {}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.send('subscription', applicationId='OTHER', status='REGISTERED').status_code, 403)
        self.assertFalse(IdeamartEvent.objects.exists())

    @override_settings(IDEAMART_CALLBACK_IPS=['192.0.2.1'])
    def test_ip_allowlist_is_enforced(self):
        self.assertEqual(self.send('subscription', status='REGISTERED').status_code, 403)

    def test_header_auth_and_trailing_slash_are_supported(self):
        response = self.client.post('/webhooks/ideamart/sms-mo/', {'applicationId': 'APP_TEST', 'sourceAddress': self.sub.subscriber_id, 'message': 'hello'}, format='json', HTTP_X_IDEAMART_CALLBACK_TOKEN='callback-secret')
        self.assertEqual(response.json(), ACK)

    def test_authenticated_probe_with_no_subscriber_is_rejected_without_queuing(self):
        for kind in ('subscription', 'charging', 'sms-mo'):
            response = self.client.post(
                f'/webhooks/ideamart/{kind}', {'applicationId': 'APP_TEST'},
                format='json', HTTP_X_IDEAMART_CALLBACK_TOKEN='callback-secret',
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {'detail': 'Invalid subscriber identifier.'})
        self.assertFalse(IdeamartEvent.objects.exists())

    def test_post_only_and_malformed_json(self):
        self.assertEqual(self.client.get('/webhooks/ideamart/sms-mo').status_code, 405)
        self.assertEqual(self.client.post('/webhooks/ideamart/sms-mo?token=callback-secret', 'null', content_type='application/json').status_code, 400)
        self.assertEqual(self.send('sms-mo', message=None).status_code, 400)

    def test_optout_stops_renewal_and_keeps_paid_period_without_network_call(self):
        paid = timezone.now() + timedelta(hours=8)
        self.sub.paid_through = paid
        self.sub.save()
        self.send('sms-mo', message='  podda   StOp  ', requestId='stop-1')
        with patch('subscriptions.client.requests.post') as network:
            process_events()
            network.assert_not_called()
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.renewal_enabled)
        self.assertEqual(self.sub.paid_through, paid)
        self.assertEqual(self.sub.status, 'cancel_pending')

    def test_stop_inside_normal_message_is_not_optout(self):
        self.send('sms-mo', message='please stop this question', requestId='normal')
        process_events()
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.renewal_enabled)

    def test_subscription_registration_and_charge_state_never_grant_payment(self):
        for status in ('REGISTERED', 'CHARGE', 'INITIAL CHARGING PENDING'):
            self.assertEqual(self.send('subscription', status=status).json(), ACK)
            self.assertEqual(process_events(), 1)
        self.assertEqual(IdeamartEvent.objects.filter(state='processed').count(), 3)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.has_access)

    def test_timestamp_free_register_unregister_register_cycle(self):
        for status in ['REGISTERED', 'UNREGISTERED', 'REGISTERED']:
            self.send('subscription', status=status, timeStamp=None)
            process_events()
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.provider_registered)
        self.assertFalse(self.sub.renewal_enabled)

    def test_stale_lifecycle_does_not_override_newer_state(self):
        self.send('subscription', status='UNREGISTERED', timeStamp='20261119120000')
        self.send('subscription', status='REGISTERED', timeStamp='20261119110000')
        process_events()
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.provider_registered)
        self.assertEqual(IdeamartEvent.objects.filter(state='ignored').count(), 1)

    def test_matching_success_reconciles_unknown_charge_once(self):
        charge = self.charge()
        fields = {'externalTrxId': charge.external_transaction_id, 'internalTrxId': 'gateway-1', 'statusCode': 'S1000'}
        self.send('charging', **fields)
        process_events()
        self.sub.refresh_from_db()
        paid = self.sub.paid_through
        self.assertTrue(self.sub.has_access)
        self.send('charging', retry=None, **fields)
        process_events()
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.paid_through, paid)
        charge.refresh_from_db()
        self.assertEqual(charge.status, 'succeeded')

    def test_wrong_subscriber_or_missing_internal_reference_cannot_unlock(self):
        charge = self.charge()
        self.send('charging', subscriberId='tel:different-mask', externalTrxId=charge.external_transaction_id, internalTrxId='gateway', statusCode='S1000')
        self.send('charging', externalTrxId=charge.external_transaction_id, internalTrxId=None, statusCode='S1000')
        process_events()
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.has_access)
        self.assertEqual(IdeamartEvent.objects.filter(state='ignored').count(), 2)

    def test_failure_records_provider_outcome(self):
        charge = self.charge()
        self.send('charging', externalTrxId=charge.external_transaction_id, statusCode='E1378', statusDetail=None)
        process_events()
        charge.refresh_from_db()
        self.assertEqual(charge.status, 'failed')
        self.assertEqual(charge.provider_status_code, 'E1378')

    def test_missing_local_mapping_is_retained_for_retry(self):
        self.send('charging', externalTrxId='not-created-yet', internalTrxId='gateway', statusCode='S1000')
        process_events()
        event = IdeamartEvent.objects.get()
        self.assertEqual(event.state, 'pending')
        self.assertEqual(event.attempts, 1)
        self.assertGreater(event.available_at, timezone.now())

    def test_worker_rolls_back_effects_after_processing_failure(self):
        charge = self.charge()
        self.send('charging', externalTrxId=charge.external_transaction_id, internalTrxId='gateway', statusCode='S1000')
        with patch('subscriptions.webhooks.complete_charge', side_effect=RuntimeError('database error')):
            process_events()
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.has_access)
        self.assertEqual(IdeamartEvent.objects.get().state, 'pending')

    def test_banner_writes_require_admin(self):
        self.assertEqual(self.client.post('/api/learning/banners/', {'title': 'Forged'}, format='json').status_code, 401)
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.post('/api/learning/banners/', {'title': 'Forged'}, format='json').status_code, 403)
