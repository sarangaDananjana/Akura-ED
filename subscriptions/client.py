from decimal import Decimal, InvalidOperation
import logging
import re
from urllib.parse import urlparse
import requests
from django.conf import settings
from rest_framework.exceptions import APIException
from django.utils.translation import get_language
from .models import normalize_provider_status


logger = logging.getLogger(__name__)
NOT_REGISTERED_CODES = ('E1356', 'E1365')


class BillingUnavailable(APIException):
    status_code = 503
    default_detail = 'Mobile subscriptions are temporarily unavailable. Please try again later.'
    default_code = 'billing_unavailable'

    def __init__(self, detail=None, code=None):
        if detail is None and (get_language() or '').startswith('si'):
            detail = 'ජංගම දායකත්ව සේවාව තාවකාලිකව ලබාගත නොහැක. පසුව නැවත උත්සාහ කරන්න.'
        super().__init__(detail, code)


class ProviderError(Exception):
    def __init__(self, code, detail='', uncertain=False):
        self.code = code
        self.detail = str(detail)[:512]
        self.uncertain = uncertain
        super().__init__(code)


def is_placeholder(value):
    return not value or str(value).upper().startswith(('YOUR_', 'PLACEHOLDER', 'REPLACE_'))


def is_definitive_debit_failure(code):
    # These provider codes can leave the debit outcome unresolved.
    return bool(re.fullmatch(r'E[0-9]{4}', code)) and code not in {
        'E1308', 'E1360', 'E1363', 'E1376', 'E1379',
    }


def current_plan():
    try:
        amount = Decimal(settings.IDEAMART_DAILY_AMOUNT).quantize(Decimal('0.01'))
        if not amount.is_finite() or amount <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise BillingUnavailable()
    return {
        'name': 'Podda +', 'amount': str(amount), 'currency': 'LKR',
        'interval': 'day', 'interval_hours': 24,
        'version': f'daily-lkr-{amount}-v1',
        'description': 'All subjects, flashcards and exam practice. Renews daily until cancelled.',
        'supported_networks': ['Dialog', 'Airtel', 'Hutch'],
    }


class IdeamartClient:
    def ensure_configured(self):
        if not settings.IDEAMART_ENABLED or any(is_placeholder(value) for value in (
            settings.IDEAMART_APP_ID, settings.IDEAMART_PASSWORD,
            settings.IDEAMART_APP_CODE, settings.IDEAMART_CALLBACK_TOKEN,
        )):
            raise BillingUnavailable()
        parsed = urlparse(settings.IDEAMART_BASE_URL)
        if parsed.scheme != 'https' or parsed.hostname not in ('api.ideamart.io', 'api.dialog.lk'):
            raise BillingUnavailable()

    def post(self, path, payload):
        self.ensure_configured()
        data = {'applicationId': settings.IDEAMART_APP_ID, 'password': settings.IDEAMART_PASSWORD, **payload}
        try:
            response = requests.post(
                settings.IDEAMART_BASE_URL.rstrip('/') + path,
                json=data, timeout=settings.IDEAMART_TIMEOUT_SECONDS,
                headers={'Content-Type': 'application/json'}, allow_redirects=False,
            )
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict) or not isinstance(result.get('statusCode'), str):
                raise ValueError('Invalid provider response')
            code = result['statusCode']
            if code in ('E1303', 'E1304', 'E1309', 'E1313', 'E1328', 'E1336', 'E1343', 'E1381'):
                logger.warning('Ideamart provisioning response for %s: %s', path, code)
            return result
        except (requests.RequestException, ValueError) as error:
            # An uncertain debit is never retried automatically: the provider may have charged it.
            raise ProviderError('transport_error', uncertain=True) from error

    @staticmethod
    def require_success(result):
        if result.get('statusCode') != 'S1000':
            raise ProviderError(result.get('statusCode', 'invalid_response'), result.get('statusDetail', ''))
        return result

    def request_otp(self, phone, application_hash, metadata):
        app_code = (settings.IDEAMART_WEB_APP_CODE if metadata.get('client') in ('WebSite', 'DESKTOP')
                    else settings.IDEAMART_APP_CODE)
        result = self.post('/subscription/otp/request', {
            'subscriberId': 'tel:' + phone, 'applicationHash': application_hash,
            'applicationMetaData': {**metadata, 'appCode': app_code},
        })
        self.require_success(result)
        reference = result.get('referenceNo')
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 255:
            raise ProviderError('invalid_response', uncertain=True)
        return result

    def verify_otp(self, reference, otp):
        try:
            result = self.require_success(self.post('/subscription/otp/verify', {
                'referenceNo': reference, 'otp': otp,
            }))
        except ProviderError as error:
            if error.code not in ('E1850', 'E1851', 'E1852'):
                safe_code = error.code if (
                    error.code in ('transport_error', 'invalid_response') or re.fullmatch(r'E[0-9]{4}', error.code)
                ) else 'unclassified'
                cause = error.__cause__
                logger.warning('Ideamart OTP verification failed: code=%s cause=%s',
                               safe_code, type(cause).__name__ if cause else 'provider_response')
            raise

        raw_status = result.get('subscriptionStatus')
        status = normalize_provider_status(raw_status)
        subscriber = result.get('subscriberId')
        valid_subscriber = (isinstance(subscriber, str) and subscriber.startswith('tel:')
                            and 4 < len(subscriber) <= 255 and not any(c.isspace() for c in subscriber))
        if status and status != 'UNREGISTERED' and (valid_subscriber or subscriber in (None, '')):
            return result
        if raw_status in (None, '') and valid_subscriber:
            return result
        safe_status = status if status in ('REGISTERED', 'UNREGISTERED', 'PENDING',
                                           'PENDING CHARGE', 'TEMPORARY BLOCKED') else 'missing_or_other'
        logger.warning('Ideamart OTP verification returned S1000: subscription_status=%s valid_subscriber=%s',
                       safe_status, valid_subscriber)
        raise ProviderError('invalid_response', uncertain=True)

    def send_login_otp(self, subscriber_id, otp):
        response = self.require_success(self.post('/sms/send', {
            'destinationAddresses': [subscriber_id],
            'message': f'Your Exam Podda sign-in code is {otp}. Valid for 5 minutes. Do not share this code.',
        }))
        destinations = response.get('destinationResponses')
        if isinstance(destinations, list):
            destination = next((item for item in destinations if isinstance(item, dict)
                                and item.get('address') == subscriber_id), None)
            self.require_success(destination or {})
        return response

    def unsubscribe(self, subscriber_id):
        try:
            result = self.require_success(self.post('/subscription/send', {
                'version': '1.0', 'action': '0', 'subscriberId': subscriber_id,
            }))
            if not result.get('subscriptionStatus'):
                result = self.get_status(subscriber_id)
        except ProviderError as error:
            if error.code in NOT_REGISTERED_CODES:
                return
            raise
        if result.get('subscriptionStatus') != 'UNREGISTERED':
            raise ProviderError('cancel_pending', uncertain=True)
        return result

    def get_status(self, subscriber_id):
        return self.require_success(self.post('/subscription/getStatus', {'subscriberId': subscriber_id}))

    def debit(self, charge):
        payload = {
            'subscriberId': charge.subscriber_id,
            'externalTrxId': charge.external_transaction_id,
            'paymentInstrument': 'MobileAccount', 'amount': str(charge.amount), 'currency': 'LKR',
        }
        if not is_placeholder(settings.IDEAMART_ACCOUNT_ID):
            payload['accountId'] = settings.IDEAMART_ACCOUNT_ID
        return self.post('/caas/direct/debit', payload)
