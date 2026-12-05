import hashlib
import hmac
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone
from django.views.generic import TemplateView
from rest_framework import permissions
from rest_framework.response import Response
from backend.throttles import TrustedScopedRateThrottle as ScopedRateThrottle
from rest_framework.views import APIView
from users.serializers import CustomTokenObtainPairSerializer, UserSerializer
from .client import current_plan, is_placeholder, IdeamartClient, ProviderError, PENDING_REGISTRATION_STATUSES
from .models import Subscription, OtpChallenge, Charge, ProviderNotification
from .permissions import has_learning_access
from .serializers import OtpRequestSerializer, OtpVerifySerializer, PhoneLoginRequestSerializer
from .services import (
    request_otp, request_phone_login, verify_otp, charge_if_due, cancel_subscription,
    has_current_renewal, FlowError, RegistrationPending,
)


def subscription_snapshot(user):
    try:
        sub = user.subscription
    except ObjectDoesNotExist:
        sub = None
    plan = current_plan()
    renewing = bool(sub and has_current_renewal(sub, plan))
    data = {
        'plan': plan, 'status': sub.status if sub else 'none',
        'has_access': has_learning_access(user),
        'access_exempt': bool(user.is_staff or user.role in ('teacher', 'admin')),
        'provider_registered': sub.provider_registered if sub else False,
        'provider_link_required': bool(sub and sub.provider_registered and not sub.subscriber_id),
        'renewal_enabled': renewing,
        'paid_through': sub.paid_through if sub else None,
        'next_billing_at': sub.next_billing_at if renewing else None,
        'phone_number': sub.masked_phone if sub else None,
        'server_time': timezone.now(), 'last_charge': None,
        'payment_issue': None,
    }
    if sub:
        latest = sub.charges.first()
        if latest:
            data['last_charge'] = {'status': latest.status, 'amount': str(latest.amount),
                                   'reference': latest.external_transaction_id[-8:], 'created_at': latest.created_at,
                                   'provider_status_code': latest.provider_status_code}
            if not data['has_access']:
                data['payment_issue'] = 'insufficient_balance' if latest.status == Charge.Status.FAILED and latest.provider_status_code == 'E1378' else 'confirmation_pending' if latest.status in (Charge.Status.PENDING, Charge.Status.UNKNOWN) else 'payment_due'
    return data


class SubscriptionTermsView(TemplateView):
    template_name = 'subscription_terms.html'

    def get_context_data(self, **kwargs):
        return super().get_context_data(daily_price=current_plan()['amount'].removesuffix('.00'), **kwargs)


class PlanView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response(current_plan())


class OtpRequestView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'subscription_otp'

    def post(self, request):
        serializer = OtpRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        challenge = request_otp(data['phone_number'], data['plan_version'],
                                {key: data[key] for key in ('client', 'device', 'os')}, request.user)
        return otp_response(challenge)


def otp_response(challenge):
    login = challenge.mode == OtpChallenge.Mode.TEXT_LOGIN
    pending = getattr(challenge, 'delivery_pending', False)
    data = {'challenge_id': str(challenge.pk), 'expires_at': challenge.expires_at,
            'resend_after_seconds': settings.IDEAMART_OTP_COOLDOWN_SECONDS,
            'phone_number': challenge.subscription.masked_phone,
            'purpose': 'login' if login else 'subscribe', 'delivery_pending': pending}
    if not login:
        data.update(amount=str(challenge.consent_amount), currency='LKR', interval='day')
    return Response(data, status=202 if pending else 200)


class PhoneLoginRequestView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'subscription_otp'

    def post(self, request):
        serializer = PhoneLoginRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return otp_response(request_phone_login(serializer.validated_data['phone_number']))


class OtpVerifyView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'subscription_verify'
    login_only = False

    def post(self, request):
        serializer = OtpVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = verify_otp(**serializer.validated_data, login_only=self.login_only)
        if result is None:
            pending = RegistrationPending()
            return Response(pending.detail, status=pending.status_code)
        user, _, _, created_account = result
        token = CustomTokenObtainPairSerializer.issue_token(user)
        return Response({'access': str(token.access_token), 'refresh': str(token),
                         'user': UserSerializer(user, context={'request': request}).data,
                         'subscription': subscription_snapshot(user), 'created_account': created_account})


class PhoneLoginVerifyView(OtpVerifyView):
    login_only = True


class SubscriptionView(APIView):
    def get(self, request):
        return Response(subscription_snapshot(request.user))


class CheckPaymentView(APIView):
    throttle_scope = 'payment_check'
    """Refresh registration and report the confirmed paid period without debiting."""
    def post(self, request):
        try:
            sub = request.user.subscription
        except ObjectDoesNotExist:
            return Response(subscription_snapshot(request.user))
        provider_status = None
        if sub.subscriber_id:
            try:
                result = IdeamartClient().get_status(sub.subscriber_id)
            except ProviderError:
                raise FlowError('Could not verify your mobile subscription. Please try again.',
                                'provider_unavailable', 503)
            provider_status = result.get('subscriptionStatus')
            if provider_status not in ('REGISTERED', 'UNREGISTERED', *PENDING_REGISTRATION_STATUSES):
                raise FlowError('The mobile network has not confirmed your subscription status.',
                                'provider_unavailable', 503)
            with transaction.atomic():
                sub = Subscription.objects.select_for_update().get(pk=sub.pk)
                if provider_status == 'UNREGISTERED':
                    sub.provider_registered = False
                    sub.renewal_enabled = False
                    sub.next_billing_at = None
                    sub.status = Subscription.Status.CANCELLED
                    sub.cancelled_at = sub.cancelled_at or timezone.now()
                    sub.save()
                elif provider_status == 'REGISTERED':
                    # Registration does not establish a successful daily debit or renew consent.
                    sub.provider_registered = True
                    sub.save(update_fields=['provider_registered', 'updated_at'])
        request.user.refresh_from_db()
        snapshot = subscription_snapshot(request.user)
        snapshot['provider_subscription_status'] = provider_status
        return Response(snapshot)


class CancelView(APIView):
    def post(self, request):
        try:
            sub = request.user.subscription
        except ObjectDoesNotExist:
            raise FlowError('There is no subscription to cancel.', 'no_subscription', 404)
        cancel_subscription(sub.pk)
        request.user.refresh_from_db()
        return Response(subscription_snapshot(request.user))


class RetryPaymentView(APIView):
    throttle_scope = 'payment_retry'
    def post(self, request):
        try:
            sub = request.user.subscription
        except ObjectDoesNotExist:
            raise FlowError('Confirm your phone number to start a subscription.', 'no_subscription', 404)
        if not has_current_renewal(sub, current_plan()):
            raise FlowError('Confirm a new subscription code to resume daily billing.', 'consent_required', 409)
        charge_if_due(sub.pk, explicit_retry=True)
        request.user.refresh_from_db()
        return Response(subscription_snapshot(request.user))


class HistoryView(APIView):
    def get(self, request):
        records = Charge.objects.filter(billed_user=request.user)[:30]
        return Response([{'id': item.pk, 'amount': str(item.amount), 'currency': item.currency,
                          'status': item.status, 'created_at': item.created_at,
                          'reference': item.external_transaction_id[-8:]} for item in records])


class ProviderNotificationView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, callback_token):
        configured_token = settings.IDEAMART_CALLBACK_TOKEN
        if is_placeholder(configured_token) or not hmac.compare_digest(callback_token, configured_token):
            return Response({'detail': 'Invalid callback credentials.'}, status=403)
        if settings.IDEAMART_CALLBACK_IPS and request.META.get('REMOTE_ADDR') not in settings.IDEAMART_CALLBACK_IPS:
            return Response({'detail': 'Callback source is not allowed.'}, status=403)
        data = request.data
        if not isinstance(data, dict) or data.get('applicationId') != settings.IDEAMART_APP_ID:
            return Response({'detail': 'Invalid application.'}, status=403)
        provider_status = data.get('status')
        subscriber_id = str(data.get('subscriberId', ''))
        timestamp = str(data.get('timeStamp', ''))
        if provider_status not in ('REGISTERED', 'UNREGISTERED', *PENDING_REGISTRATION_STATUSES) or not subscriber_id.startswith('tel:'):
            return Response({'detail': 'Invalid subscription notification.'}, status=400)
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with transaction.atomic():
            sub = Subscription.objects.select_for_update().filter(subscriber_id=subscriber_id).first()
            notification, created = ProviderNotification.objects.get_or_create(fingerprint=fingerprint, defaults={
                'subscription': sub, 'subscriber_id': subscriber_id,
                'provider_status': provider_status, 'provider_timestamp': timestamp,
            })
            if created and sub:
                event_time = None
                try:
                    event_time = datetime.strptime(timestamp, '%Y%m%d%H%M%S').replace(tzinfo=ZoneInfo('Asia/Colombo'))
                except ValueError:
                    pass
                stale = bool(event_time and sub.consented_at and event_time < sub.consented_at.replace(microsecond=0))
                if not stale and provider_status == 'UNREGISTERED':
                    sub.provider_registered = False
                    sub.renewal_enabled = False
                    sub.next_billing_at = None
                    sub.status = Subscription.Status.CANCELLED
                    sub.cancelled_at = sub.cancelled_at or timezone.now()
                    sub.save()
                elif not stale and provider_status == 'REGISTERED':
                    sub.provider_registered = True
                    sub.save(update_fields=['provider_registered', 'updated_at'])
                # REGISTERED and CHARGE never prove payment; only matching CaaS confirmation does.
        return Response({'statusCode': 'S1000', 'statusDetail': 'Success'})
