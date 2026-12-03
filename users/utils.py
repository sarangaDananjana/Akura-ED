import secrets
import requests
import os
import logging

logger = logging.getLogger(__name__)


class SmsDeliveryUncertain(Exception):
    """Text.lk may have sent the code before its response was lost."""

def generate_otp_code():
    """Generates a 6-digit random OTP"""
    return str(100000 + secrets.randbelow(900000))

def send_text_login_sms(phone, otp_code):
    return _send_textlk_sms(phone, f'Your Exam Podda sign-in code is {otp_code}. It expires in 5 minutes.')


def send_otp_sms(phone, otp_code):
    try:
        return _send_textlk_sms(phone, f'Your Exam Podda password reset code is {otp_code}. It expires in 5 minutes.')
    except SmsDeliveryUncertain:
        return True


def _send_textlk_sms(phone, message):
    api_key = os.environ.get("TEXT_LK_API_KEY")
    if not api_key or api_key.startswith('YOUR_'):
        logger.warning('Text.lk API key is not configured.')
        return False
    recipient = phone.strip().replace(' ', '').removeprefix('+')
    if recipient.startswith('0'):
        recipient = '94' + recipient[1:]

    try:
        response = requests.post(
            "https://app.text.lk/api/v3/sms/send",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            },
            json={
                "recipient": recipient,
                "sender_id": os.environ.get('TEXT_LK_SENDER_ID', 'One Mind'),
                "type": "plain",
                "message": message
            },
            timeout=5,
            allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            logger.warning('Text.lk returned HTTP %s.', response.status_code)
            return False
        try:
            result = response.json()
        except ValueError:
            raise SmsDeliveryUncertain from None
        status = str(result.get('status', '')).lower() if isinstance(result, dict) else ''
        if status == 'success':
            return True
        if status in ('error', 'fail', 'failed'):
            return False
        raise SmsDeliveryUncertain
    except requests.exceptions.ConnectTimeout:
        return False
    except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError):
        raise SmsDeliveryUncertain from None
    except requests.exceptions.RequestException as error:
        logger.warning('Text.lk request failed (%s).', type(error).__name__)
        return False
