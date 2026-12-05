"""Durable Ideamart inbox: callbacks only authenticate, validate and enqueue."""
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import permissions
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .client import PENDING_REGISTRATION_STATUSES, is_definitive_debit_failure, is_placeholder
from .models import Charge, IdeamartEvent, Subscription
from .services import complete_charge

ACK = {'statusCode': 'S1000', 'statusDetail': 'Success'}


def string(data, key):
    value = data.get(key)
    return value if isinstance(value, str) else ''


def event_time(value):
    try:
        parsed = parse_datetime(value)
        if parsed is None:
            parsed = datetime.strptime(value, '%Y%m%d%H%M%S')
        return timezone.make_aware(parsed, ZoneInfo('Asia/Colombo')) if timezone.is_naive(parsed) else parsed
    except (ValueError, TypeError, OverflowError):
        # The provider's documented compact example is itself not a valid date.
        return None


class IdeamartWebhookView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = []
    parser_classes = [JSONParser]
    kind = None

    def post(self, request):
        secret = settings.IDEAMART_CALLBACK_TOKEN
        supplied = request.headers.get('X-Ideamart-Callback-Token') or request.query_params.get('token', '')
        if is_placeholder(secret) or not hmac.compare_digest(supplied, secret):
            return Response({'detail': 'Invalid callback credentials.'}, status=403)
        if settings.IDEAMART_CALLBACK_IPS and request.META.get('REMOTE_ADDR') not in settings.IDEAMART_CALLBACK_IPS:
            return Response({'detail': 'Callback source is not allowed.'}, status=403)
        data = request.data
        if not isinstance(data, dict):
            return Response({'detail': 'Expected a JSON object.'}, status=400)
        application = data.get('applicationId')
        if self.kind in ('sms-mo', 'charging') and application in (None, ''):
            application = settings.IDEAMART_APP_ID
        if is_placeholder(settings.IDEAMART_APP_ID) or application != settings.IDEAMART_APP_ID:
            return Response({'detail': 'Invalid application.'}, status=403)
        subscriber = string(data, 'sourceAddress' if self.kind == 'sms-mo' else 'subscriberId')
        if not subscriber.startswith('tel:') or len(subscriber) <= 4 or len(subscriber) > 255:
            return Response({'detail': 'Invalid subscriber identifier.'}, status=400)
        if self.kind == 'sms-mo':
            if not isinstance(data.get('message'), str):
                return Response({'detail': 'Expected SMS message text.'}, status=400)
            identity = [application, string(data, 'requestId')]
            has_reference = bool(identity[1])
        elif self.kind == 'charging':
            if not string(data, 'externalTrxId') or not string(data, 'statusCode'):
                return Response({'detail': 'Missing transaction reference or status.'}, status=400)
            identity = [application, string(data, 'externalTrxId'), string(data, 'internalTrxId'), string(data, 'statusCode'), subscriber]
            has_reference = True
        else:
            if not string(data, 'status'):
                return Response({'detail': 'Missing subscription status.'}, status=400)
            identity = [application, subscriber, string(data, 'status').upper(), string(data, 'timeStamp')]
            # Timestamp-free state transitions are applied idempotently by the worker.
            has_reference = bool(identity[-1])
        material = identity if has_reference else data
        if self.kind == 'subscription' and not has_reference:
            # With no provider time/ID, repeated identical payloads may also be
            # legitimate register/unregister/register cycles. Apply each state
            # transition safely rather than suppressing future registrations.
            material = [data, uuid.uuid4().hex]
        fingerprint = hashlib.sha256(json.dumps([self.kind, material], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        # A single durable write precedes ACK. A database failure returns 5xx so
        # Ideamart can retry; no debit, provider call or entitlement work runs here.
        IdeamartEvent.objects.get_or_create(fingerprint=fingerprint, defaults={
            'kind': self.kind, 'subscriber_id': subscriber, 'payload': data,
        })
        return Response(ACK)


class SmsMoWebhookView(IdeamartWebhookView):
    kind = 'sms-mo'


class ChargingWebhookView(IdeamartWebhookView):
    kind = 'charging'


class SubscriptionWebhookView(IdeamartWebhookView):
    kind = 'subscription'


def _apply(event):
    data = event.payload
    if event.kind == 'charging':
        charge = Charge.objects.select_for_update().filter(
            external_transaction_id=string(data, 'externalTrxId')).first()
        if charge is None:
            raise ValueError('Awaiting matching local charge.')
        internal = string(data, 'internalTrxId')
        subscriber_id = charge.subscriber_id or (charge.subscription.subscriber_id if charge.subscription_id else '')
        if subscriber_id != event.subscriber_id:
            return 'ignored', 'Subscriber does not match the charge.'
        if charge.internal_transaction_id and internal and charge.internal_transaction_id != internal:
            return 'ignored', 'Gateway reference does not match the charge.'
        code = string(data, 'statusCode')
        if code == 'S1000' and not internal:
            return 'ignored', 'Success has no gateway transaction reference.'
        if code != 'S1000' and not is_definitive_debit_failure(code):
            return 'ignored', 'Charging outcome requires confirmation.'
        completed = Charge.objects.filter(period_start=charge.period_start, status=Charge.Status.SUCCEEDED)
        if charge.subscription_id is not None:
            completed = completed.filter(subscription_id=charge.subscription_id)
        else:
            completed = completed.filter(subscription__isnull=True, subscriber_id=subscriber_id)
        if completed.exclude(pk=charge.pk).exists():
            return 'ignored', 'This billing period is already confirmed.'
        complete_charge(charge.pk, Charge.Status.SUCCEEDED if code == 'S1000' else Charge.Status.FAILED,
                        code, string(data, 'statusDetail'), internal, evidence=f'Ideamart callback {event.fingerprint}')
        return 'processed', ''

    sub = Subscription.objects.select_for_update().filter(subscriber_id=event.subscriber_id).first()
    if sub is None:
        if event.kind == 'sms-mo':
            return 'processed', 'SMS retained; subscriber has no linked account.'
        raise ValueError('Awaiting verified subscriber mapping.')
    if event.kind == 'sms-mo':
        words = string(data, 'message').strip().upper().split()
        keyword = getattr(settings, 'IDEAMART_SMS_KEYWORD', '').strip().upper()
        command = words[1] if keyword and len(words) > 1 and words[0] == keyword else words[0] if words else ''
        if command in ('STOP', 'UNSUB', 'UNSUBSCRIBE', 'OFF'):
            sub.renewal_enabled = False
            sub.next_billing_at = None
            sub.cancelled_at = sub.cancelled_at or timezone.now()
            sub.status = Subscription.Status.CANCEL_PENDING if sub.provider_registered else Subscription.Status.CANCELLED
            sub.save()
            # Existing billing worker retries provider cancellation independently.
        return 'processed', ''

    status = string(data, 'status').upper()
    occurred = event_time(string(data, 'timeStamp'))
    prior = event_time(sub.last_provider_timestamp)
    if occurred and ((prior and occurred < prior) or (sub.consented_at and occurred < sub.consented_at.replace(microsecond=0))):
        return 'ignored', 'Stale lifecycle notification.'
    if status == 'UNREGISTERED':
        sub.provider_registered = False
        sub.renewal_enabled = False
        sub.next_billing_at = None
        sub.status = Subscription.Status.CANCELLED
        sub.cancelled_at = sub.cancelled_at or timezone.now()
    elif status == 'REGISTERED':
        sub.provider_registered = True
        # A lifecycle message never establishes payment or fresh billing consent.
    elif status not in PENDING_REGISTRATION_STATUSES:
        return 'ignored', 'Unknown lifecycle state retained for review.'
    sub.provider_frequency = string(data, 'frequency')[:64]
    if occurred:
        sub.last_provider_timestamp = string(data, 'timeStamp')[:64]
    sub.save()
    return 'processed', ''


def process_events(limit=100):
    now = timezone.now()
    ids = list(IdeamartEvent.objects.filter(state='pending', available_at__lte=now).order_by('received_at', 'pk').values_list('pk', flat=True)[:limit])
    count = 0
    for event_id in ids:
        try:
            with transaction.atomic():
                event = IdeamartEvent.objects.select_for_update().get(pk=event_id)
                if event.state != 'pending' or event.available_at > timezone.now():
                    continue
                event.state, event.note = _apply(event)
                event.processed_at = timezone.now()
                event.attempts += 1
                event.save()
                count += 1
        except Exception:
            # Roll back all business effects, then back off durably. Do not log
            # subscriber identifiers, message bodies or callback credentials.
            with transaction.atomic():
                event = IdeamartEvent.objects.select_for_update().get(pk=event_id)
                if event.state != 'pending':
                    continue
                event.attempts += 1
                event.note = 'Processing deferred; check subscriber mapping and transaction records.'
                event.available_at = timezone.now() + timedelta(seconds=min(3600, 30 * 2 ** min(event.attempts, 7)))
                event.save(update_fields=['attempts', 'note', 'available_at'])
    return count
