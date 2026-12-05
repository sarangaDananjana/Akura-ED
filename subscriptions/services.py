import secrets
import re
from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password, check_password
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import APIException
from users.utils import generate_otp_code, send_text_login_sms, SmsDeliveryUncertain
from .client import (
    IdeamartClient, ProviderError, BillingUnavailable, current_plan,
    is_definitive_debit_failure, PENDING_REGISTRATION_STATUSES,
)
from .models import Subscription, OtpChallenge, Charge
from .messages import local_message


class FlowError(APIException):
    def __init__(self, detail, code='invalid_request', status_code=400):
        self.status_code = status_code
        super().__init__({'detail': local_message(code, detail), 'code': code}, code)


class RegistrationPending(FlowError):
    def __init__(self):
        super().__init__('Ideamart is still confirming your registration. Try again after the confirmation SMS arrives.',
                         'registration_pending', 409)


def normalize_phone(value):
    number = re.sub(r'[\s()-]', '', str(value)).removeprefix('+')
    if number.startswith('0'):
        number = '94' + number[1:]
    if not re.fullmatch(r'947\d{8}', number):
        raise FlowError('Enter a valid Sri Lankan mobile number, such as 077 123 4567.', 'invalid_phone')
    return number


def has_current_renewal(sub, plan):
    return (sub.renewal_enabled and sub.consent_version == plan['version']
            and sub.daily_amount == Decimal(plan['amount']))


def _reserve_otp_request(phone, linked_user=None):
    now = timezone.now()
    with transaction.atomic():
        sub, _ = Subscription.objects.get_or_create(phone_number=phone)
        sub = Subscription.objects.select_for_update().get(pk=sub.pk)
        _check_phone_sign_in_user(sub.user or linked_user)
        if linked_user:
            if sub.user_id and sub.user_id != linked_user.pk:
                raise FlowError('This number belongs to another account. Sign out and use phone sign-in.', 'number_linked', 409)
            if Subscription.objects.filter(user=linked_user).exclude(pk=sub.pk).exists():
                raise FlowError('Your account already has a linked number. Contact support to change it.', 'account_linked', 409)
        if sub.last_otp_requested_at:
            elapsed = (now - sub.last_otp_requested_at).total_seconds()
            if elapsed < settings.IDEAMART_OTP_COOLDOWN_SECONDS:
                raise FlowError('Please wait a minute before requesting another code.', 'otp_cooldown', 429)
        sub.last_otp_requested_at = now
        sub.save(update_fields=['last_otp_requested_at', 'updated_at'])
    return sub


def request_otp(phone, plan_version, metadata, user=None):
    client = IdeamartClient()
    client.ensure_configured()
    plan = current_plan()
    if plan_version != plan['version']:
        raise FlowError('The subscription details changed. Review the daily price and try again.', 'plan_changed', 409)
    phone = normalize_phone(phone)
    linked_user = user if user and user.is_authenticated else None
    sub = _reserve_otp_request(phone, linked_user)

    challenge = OtpChallenge(
        subscription=sub, linked_user=linked_user,
        consent_version=plan['version'], consent_amount=Decimal(plan['amount']),
        expires_at=timezone.now() + timedelta(seconds=settings.IDEAMART_OTP_TTL_SECONDS),
    )
    try:
        registration = _registration_status(sub) if sub.provider_registered or sub.subscriber_id else None
        if registration in PENDING_REGISTRATION_STATUSES:
            raise RegistrationPending()
        if registration != 'REGISTERED':
            try:
                response = client.request_otp(phone, challenge.id.hex, metadata)
                challenge.provider_reference = response['referenceNo']
            except ProviderError as error:
                if error.code != 'E1351':
                    raise
                _require_registration(sub)
                registration = 'REGISTERED'
        if registration == 'REGISTERED':
            if not linked_user or has_current_renewal(sub, plan):
                return _request_text_code(sub, linked_user)
            if not sub.subscriber_id:
                raise _subscriber_link_required()
            _send_sign_in_code(client, challenge, sub)
    except ProviderError as error:
        raise FlowError('The mobile network could not send your code. Check your number and try again.', 'otp_delivery_failed', 503) from error
    challenge.save()
    return challenge


def request_phone_login(phone):
    sub = _reserve_otp_request(normalize_phone(phone))
    _require_registration(sub)
    return _request_text_code(sub)


def _registration_status(sub):
    try:
        result = IdeamartClient().get_status(sub.subscriber_id or f'tel:{sub.phone_number}')
    except ProviderError as error:
        if error.code in ('E1356', 'E1365'):
            return 'UNREGISTERED'
        raise FlowError('Could not check your Ideamart registration. Try again later.',
                        'registration_check_unavailable', 503) from error
    status = result.get('subscriptionStatus')
    if status not in ('REGISTERED', 'UNREGISTERED', *PENDING_REGISTRATION_STATUSES):
        raise FlowError('Could not check your Ideamart registration. Try again later.',
                        'registration_check_unavailable', 503)
    return status


def _require_registration(sub):
    status = _registration_status(sub)
    if status in PENDING_REGISTRATION_STATUSES:
        raise RegistrationPending()
    if status != 'REGISTERED':
        raise FlowError('Start your subscription to register this number.', 'no_subscription', 404)


def _subscriber_link_required():
    return FlowError('Your Ideamart registration still needs to be linked. Contact support for help.',
                     'registered_number_needs_recovery', 409)


def _check_phone_sign_in_user(user):
    if user and (not user.is_active or user.is_staff or user.is_superuser or user.role != 'student'):
        raise FlowError('This account is unavailable for phone sign-in.', 'account_unavailable', 403)


def _request_text_code(sub, linked_user=None):
    otp = generate_otp_code()
    with transaction.atomic():
        sub = Subscription.objects.select_for_update().get(pk=sub.pk)
        _check_phone_sign_in_user(sub.user or linked_user)
        challenge = OtpChallenge.objects.create(
            subscription=sub, linked_user=linked_user, mode=OtpChallenge.Mode.TEXT_LOGIN,
            otp_digest=make_password(otp), consent_amount=Decimal('0.00'), consent_version='',
            expires_at=timezone.now() + timedelta(seconds=settings.IDEAMART_LOGIN_OTP_TTL_SECONDS),
        )
    try:
        sent = send_text_login_sms(sub.phone_number, otp)
    except SmsDeliveryUncertain:
        challenge.delivery_pending = True
    else:
        if not sent:
            challenge.expires_at = timezone.now()
            challenge.save(update_fields=['expires_at'])
            raise FlowError('Could not send your sign-in code. Try again in a minute.', 'otp_delivery_failed', 503)
    return challenge


def _send_sign_in_code(client, challenge, sub):
    otp = f'{secrets.randbelow(1000000):06d}'
    client.send_login_otp(sub.subscriber_id, otp)
    challenge.mode = OtpChallenge.Mode.LOGIN
    challenge.otp_digest = make_password(otp)
    challenge.expires_at = timezone.now() + timedelta(seconds=settings.IDEAMART_LOGIN_OTP_TTL_SECONDS)


def verify_otp(challenge_id, otp, login_only=False):
    invalid_pending_code = False
    # Attempts are committed before the provider call, including incorrect codes.
    with transaction.atomic():
        try:
            challenge = OtpChallenge.objects.select_for_update().get(pk=challenge_id)
        except (OtpChallenge.DoesNotExist, ValueError):
            raise FlowError('This code request was not found. Request a new code.', 'invalid_challenge')
        text_login = challenge.mode == OtpChallenge.Mode.TEXT_LOGIN
        if login_only and not text_login:
            raise FlowError('Request a phone sign-in code.', 'invalid_challenge')
        if challenge.verified_at:
            raise FlowError('This code has already been used. Request a new sign-in code.', 'otp_used')
        if challenge.expires_at <= timezone.now():
            raise FlowError('Your code expired. Request a new one.', 'otp_expired')
        if not text_login:
            plan = current_plan()
            if challenge.consent_version != plan['version'] or challenge.consent_amount != Decimal(plan['amount']):
                raise FlowError('The subscription details changed. Review the daily price and request a new code.',
                                'plan_changed', 409)
        accepted_pin = challenge.mode == OtpChallenge.Mode.PROVIDER and bool(challenge.otp_digest)
        if not accepted_pin or not check_password(otp, challenge.otp_digest):
            if challenge.attempts >= 3:
                raise FlowError('You have used all three attempts. Request a new code.', 'otp_attempts_exceeded', 429)
            challenge.attempts += 1
            challenge.save(update_fields=['attempts'])
            invalid_pending_code = accepted_pin

    if invalid_pending_code:
        raise FlowError('That code is incorrect. Check your SMS and try again.', 'invalid_otp')

    if text_login:
        return _verify_text_code(challenge, otp)

    with transaction.atomic():
        challenge = OtpChallenge.objects.select_for_update().get(pk=challenge_id)
        if challenge.verified_at:
            raise FlowError('This code has already been used. Request a new code.', 'otp_used')
        sub = Subscription.objects.select_for_update().get(pk=challenge.subscription_id)
        client = IdeamartClient()
        try:
            if challenge.mode == OtpChallenge.Mode.LOGIN:
                if not check_password(otp, challenge.otp_digest):
                    raise FlowError('That code is incorrect. Check your SMS and try again.', 'invalid_otp')
                _require_registration(sub)
            elif challenge.otp_digest:
                # Another request may have recorded the carrier's acceptance while this one waited.
                if not accepted_pin and not check_password(otp, challenge.otp_digest):
                    raise FlowError('That code is incorrect. Check your SMS and try again.', 'invalid_otp')
                if _registration_status(sub) != 'REGISTERED':
                    return None
            else:
                response = client.verify_otp(challenge.provider_reference, otp)
                subscriber = response.get('subscriberId')
                pending = response.get('subscriptionStatus') != 'REGISTERED'
                if subscriber:
                    if (pending and sub.subscriber_id and sub.subscriber_id != subscriber
                            or Subscription.objects.filter(subscriber_id=subscriber).exclude(pk=sub.pk).exists()):
                        raise _subscriber_link_required()
                    sub.subscriber_id = subscriber
                if pending:
                    # Keep the carrier identifier for callbacks and a hashed proof of the accepted PIN.
                    sub.provider_registered = False
                    sub.save(update_fields=['subscriber_id', 'provider_registered', 'updated_at'])
                    challenge.otp_digest = make_password(otp)
                    challenge.save(update_fields=['otp_digest'])
                    return None
        except ProviderError as error:
            messages = {
                'E1850': ('That code is incorrect. Check your SMS and try again.', 'invalid_otp', 400),
                'E1851': ('Your code expired. Request a new one.', 'otp_expired', 400),
                'E1852': ('You have used all three attempts. Request a new code.', 'otp_attempts_exceeded', 429),
                'E1351': ('This number is already registered. Go back and choose phone sign-in.', 'already_registered_sign_in', 409),
            }
            detail, code, status_code = messages.get(error.code, (
                'The mobile network could not verify your code. Please try again later.', 'verification_unavailable', 503,
            ))
            raise FlowError(detail, code, status_code) from error

        user = sub.user or challenge.linked_user
        created_account = user is None
        _check_phone_sign_in_user(user)
        if not user:
            user = get_user_model().objects.create_user(username='student_' + secrets.token_hex(8),
                                                       phone_number=sub.phone_number, role='student')
        sub.user = user
        user.phone_number = sub.phone_number
        user.save(update_fields=['phone_number'])
        if not has_current_renewal(sub, plan) or challenge.mode == OtpChallenge.Mode.PROVIDER:
            sub.daily_amount = challenge.consent_amount
            sub.consent_version = challenge.consent_version
            sub.consented_at = timezone.now()
        sub.provider_registered = True
        sub.renewal_enabled = bool(sub.subscriber_id)
        sub.cancelled_at = None
        sub.status = Subscription.Status.ACTIVE if sub.has_access else Subscription.Status.PENDING
        if sub.renewal_enabled and not sub.next_billing_at:
            sub.next_billing_at = sub.paid_through if sub.has_access else timezone.now()
        sub.save()
        challenge.verified_at = timezone.now()
        challenge.save(update_fields=['verified_at'])

    charge = charge_if_due(sub.pk)
    sub.refresh_from_db()
    return user, sub, charge, created_account


def _verify_text_code(challenge, otp):
    if not check_password(otp, challenge.otp_digest):
        raise FlowError('That code is incorrect. Check your SMS and try again.', 'invalid_otp')
    with transaction.atomic():
        sub = Subscription.objects.select_for_update().get(pk=challenge.subscription_id)
        latest = sub.challenges.filter(mode=OtpChallenge.Mode.TEXT_LOGIN).order_by('-created_at', '-pk').first()
        if latest is None or latest.pk != challenge.pk or latest.verified_at:
            raise FlowError('This code has already been used. Request a new sign-in code.', 'otp_used')
        if latest.expires_at <= timezone.now():
            raise FlowError('Your code expired. Request a new one.', 'otp_expired')
        user = sub.user or latest.linked_user
        _check_phone_sign_in_user(user)
        _require_registration(sub)
        created_account = user is None
        if created_account:
            user = get_user_model().objects.create_user(username='student_' + secrets.token_hex(8),
                                                       phone_number=sub.phone_number, role='student')
        if not sub.user_id:
            if Subscription.objects.filter(user=user).exclude(pk=sub.pk).exists():
                raise FlowError('Your account already has a linked number.', 'account_linked', 409)
            sub.user = user
            if user.phone_number != sub.phone_number:
                user.phone_number = sub.phone_number
                user.save(update_fields=['phone_number'])
        sub.provider_registered = True
        sub.save(update_fields=['user', 'provider_registered', 'updated_at'])
        latest.verified_at = timezone.now()
        latest.save(update_fields=['verified_at'])
    return user, sub, None, created_account


def charge_if_due(subscription_id, explicit_retry=False):
    now = timezone.now()
    with transaction.atomic():
        sub = Subscription.objects.select_for_update().filter(pk=subscription_id).first()
        if not sub or not sub.user_id or not sub.user.is_active or not sub.renewal_enabled or not sub.provider_registered or not sub.subscriber_id:
            return None
        if sub.paid_through and sub.paid_through > now:
            return None
        if not has_current_renewal(sub, current_plan()):
            return None
        IdeamartClient().ensure_configured()
        # Deletion can detach a payment while the carrier is still confirming it.
        detached = Q(subscription__isnull=True, subscriber_id=sub.subscriber_id)
        unresolved = Charge.objects.filter(Q(subscription=sub) | detached,
            status__in=(Charge.Status.PENDING, Charge.Status.UNKNOWN)).first()
        if unresolved:
            return unresolved
        previous_payment = Charge.objects.filter(
            detached, status=Charge.Status.SUCCEEDED, completed_at__gt=now - timedelta(days=1),
        ).order_by('-completed_at').first()
        if previous_payment:
            _grant_paid_period(sub, previous_payment.completed_at)
            sub.save(update_fields=['paid_through', 'next_billing_at', 'status', 'updated_at'])
            return previous_payment
        period_start = sub.next_billing_at or now
        latest = sub.charges.filter(period_start=period_start).first()
        if latest:
            if latest.status in (Charge.Status.PENDING, Charge.Status.UNKNOWN, Charge.Status.SUCCEEDED):
                return latest
            # Only a definitive rejection is eligible for another attempt.
            if latest.retry_after and latest.retry_after > now:
                if not explicit_retry or (now - latest.created_at).total_seconds() < 60:
                    return latest
        sub.next_billing_at = period_start
        sub.status = Subscription.Status.PAST_DUE if sub.paid_through else Subscription.Status.PENDING
        sub.save(update_fields=['next_billing_at', 'status', 'updated_at'])
        charge = Charge.objects.create(subscription=sub, billed_user_id=sub.user_id, subscriber_id=sub.subscriber_id,
                                       period_start=period_start,
                                       attempt=latest.attempt + 1 if latest else 1, amount=sub.daily_amount)
    try:
        response = IdeamartClient().debit(charge)
        code = response.get('statusCode', '')
        if code == 'S1000' and response.get('externalTrxId') == charge.external_transaction_id and response.get('internalTrxId'):
            complete_charge(charge.pk, Charge.Status.SUCCEEDED, code, response.get('statusDetail', ''),
                            str(response['internalTrxId']))
        elif is_definitive_debit_failure(code):
            complete_charge(charge.pk, Charge.Status.FAILED, code, response.get('statusDetail', ''))
        else:
            complete_charge(charge.pk, Charge.Status.UNKNOWN, code, 'Provider confirmation did not match this transaction.')
    except ProviderError as error:
        complete_charge(charge.pk, Charge.Status.UNKNOWN if error.uncertain else Charge.Status.FAILED,
                        error.code, error.detail)
    except BillingUnavailable:
        complete_charge(charge.pk, Charge.Status.FAILED, 'configuration_unavailable')
    charge.refresh_from_db()
    return charge


def complete_charge(charge_id, result_status, code='', detail='', internal_id='', evidence=''):
    with transaction.atomic():
        charge = Charge.objects.select_for_update().get(pk=charge_id)
        if charge.status == Charge.Status.SUCCEEDED:
            return charge
        if charge.status == Charge.Status.UNKNOWN and not evidence:
            return charge
        sub = None
        if charge.subscription_id is not None:
            sub = Subscription.objects.select_for_update().get(pk=charge.subscription_id)
        now = timezone.now()
        charge.status = result_status
        charge.provider_status_code = str(code)[:32]
        charge.provider_status_detail = str(detail)[:512]
        charge.internal_transaction_id = internal_id
        charge.reconciliation_evidence = evidence
        charge.completed_at = now
        if result_status == Charge.Status.FAILED:
            charge.retry_after = now + timedelta(seconds=settings.IDEAMART_CHARGE_RETRY_SECONDS)
        charge.save()
        if sub is None:
            return charge
        if result_status == Charge.Status.SUCCEEDED:
            _grant_paid_period(sub, now)
        elif sub.renewal_enabled:
            sub.status = Subscription.Status.PAST_DUE
        sub.save()
        return charge


def _grant_paid_period(sub, completed_at):
    sub.paid_through = completed_at + timedelta(days=1)
    sub.next_billing_at = sub.paid_through if sub.renewal_enabled else None
    if sub.renewal_enabled:
        sub.status = Subscription.Status.ACTIVE
    if sub.user_id:
        get_user_model().objects.filter(pk=sub.user_id).update(is_premium=True)


def cancel_subscription(subscription_id):
    # Stop app-managed renewal immediately, even when the provider is unreachable.
    with transaction.atomic():
        sub = Subscription.objects.select_for_update().filter(pk=subscription_id).first()
        if sub is None:
            return None
        sub.renewal_enabled = False
        sub.next_billing_at = None
        sub.cancelled_at = sub.cancelled_at or timezone.now()
        sub.status = Subscription.Status.CANCEL_PENDING if sub.provider_registered else Subscription.Status.CANCELLED
        sub.save()
    if sub.provider_registered and sub.subscriber_id:
        try:
            IdeamartClient().unsubscribe(sub.subscriber_id)
        except (ProviderError, BillingUnavailable):
            return sub
        with transaction.atomic():
            sub = Subscription.objects.select_for_update().filter(pk=sub.pk).first()
            if sub and not sub.renewal_enabled:
                sub.provider_registered = False
                sub.status = Subscription.Status.CANCELLED
                sub.save()
    return sub
