import re
import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone


def normalize_provider_status(value):
    if isinstance(value, str):
        status = ' '.join(value.split())
        if re.fullmatch(r'[A-Z][A-Z0-9 _-]{0,31}', status):
            return status
    return None


def allows_app_entry(status):
    return bool(status and status not in ('PENDING', 'UNREGISTERED'))


def transaction_id():
    return uuid.uuid4().hex


class Subscription(models.Model):
    class Status(models.TextChoices):
        UNVERIFIED = 'unverified', 'Unverified'
        PENDING = 'pending', 'Awaiting payment'
        ACTIVE = 'active', 'Active'
        PAST_DUE = 'past_due', 'Payment due'
        CANCELLED = 'cancelled', 'Cancelled'
        CANCEL_PENDING = 'cancel_pending', 'Provider cancellation pending'

    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True,
                               related_name='subscription', on_delete=models.SET_NULL)
    phone_number = models.CharField(max_length=15, unique=True)
    subscriber_id = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.UNVERIFIED)
    provider_registered = models.BooleanField(default=False)
    provider_subscription_status = models.CharField(max_length=32, blank=True)
    renewal_enabled = models.BooleanField(default=False)
    daily_amount = models.DecimalField(max_digits=8, decimal_places=2, default='8.00')
    consent_version = models.CharField(max_length=100, blank=True)
    consented_at = models.DateTimeField(null=True, blank=True)
    paid_through = models.DateTimeField(null=True, blank=True)
    next_billing_at = models.DateTimeField(null=True, blank=True)
    last_otp_requested_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    provider_frequency = models.CharField(max_length=64, blank=True)
    last_provider_timestamp = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['subscriber_id'], condition=~models.Q(subscriber_id=''),
                                               name='unique_verified_provider_subscriber')]

    @property
    def has_access(self):
        return bool(self.user_id and self.paid_through and self.paid_through > timezone.now())

    @property
    def carrier_address(self):
        return self.subscriber_id or f'tel:{self.phone_number}'

    @property
    def carrier_status(self):
        return self.provider_subscription_status or ('REGISTERED' if self.provider_registered else None)

    @property
    def has_carrier_subscription(self):
        return bool(self.carrier_status and self.carrier_status != 'UNREGISTERED')

    def record_provider_status(self, status):
        self.provider_subscription_status = status
        self.provider_registered = status == 'REGISTERED'
        if status == 'UNREGISTERED':
            self.renewal_enabled = False
            self.next_billing_at = None
            self.status = self.Status.CANCELLED
            self.cancelled_at = self.cancelled_at or timezone.now()

    @property
    def masked_phone(self):
        return f'0{self.phone_number[2:4]}•••••{self.phone_number[-3:]}'

    def __str__(self):
        return f'{self.masked_phone} · {self.get_status_display()}'


class OtpChallenge(models.Model):
    class Mode(models.TextChoices):
        PROVIDER = 'provider', 'Ideamart registration OTP'
        LOGIN = 'login', 'Ideamart SMS sign-in OTP'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    subscription = models.ForeignKey(Subscription, related_name='challenges', on_delete=models.CASCADE)
    linked_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    mode = models.CharField(max_length=16, choices=Mode.choices, default=Mode.PROVIDER)
    provider_reference = models.CharField(max_length=255, blank=True)
    otp_digest = models.CharField(max_length=255, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    consent_version = models.CharField(max_length=100)
    consent_amount = models.DecimalField(max_digits=8, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)


class Charge(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'In progress'
        SUCCEEDED = 'succeeded', 'Confirmed'
        FAILED = 'failed', 'Rejected by provider'
        UNKNOWN = 'unknown', 'Needs provider reconciliation'

    subscription = models.ForeignKey(Subscription, related_name='charges', null=True, blank=True,
                                     on_delete=models.SET_NULL)
    billed_user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='subscription_charges',
                                    null=True, blank=True, on_delete=models.SET_NULL)
    subscriber_id = models.CharField(max_length=255, blank=True, db_index=True)
    external_transaction_id = models.CharField(max_length=32, unique=True, default=transaction_id)
    internal_transaction_id = models.CharField(max_length=255, blank=True)
    period_start = models.DateTimeField()
    attempt = models.PositiveIntegerField(default=1)
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=3, default='LKR')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    provider_status_code = models.CharField(max_length=32, blank=True)
    provider_status_detail = models.CharField(max_length=512, blank=True)
    reconciliation_evidence = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    retry_after = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['subscription', 'period_start', 'attempt'],
                                               name='unique_subscription_charge_attempt')]


class ProviderNotification(models.Model):
    fingerprint = models.CharField(max_length=64, unique=True)
    subscription = models.ForeignKey(Subscription, null=True, blank=True, on_delete=models.SET_NULL)
    subscriber_id = models.CharField(max_length=255)
    provider_status = models.CharField(max_length=32)
    provider_timestamp = models.CharField(max_length=64, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)


class IdeamartEvent(models.Model):
    fingerprint = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=16)
    subscriber_id = models.CharField(max_length=255)
    payload = models.JSONField()
    state = models.CharField(max_length=16, default='pending')
    attempts = models.PositiveIntegerField(default=0)
    available_at = models.DateTimeField(default=timezone.now)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        indexes = [models.Index(fields=['state', 'available_at'], name='ideamart_inbox_pending')]
