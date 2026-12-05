"""Trace the Ideamart registration OTP from the deployed Django environment."""

import argparse
import getpass
import json
import os
import re
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4


MOBILE_METADATA = {"client": "MOBILEAPP", "device": "Android device", "os": "Android"}
STATUS_CODE = re.compile(r"[SE][0-9]{4}")
REGISTRATION_STATUS = re.compile(r"[A-Z][A-Z _-]{0,31}")


def report(stage, **values):
    print(json.dumps({"stage": stage, "time": datetime.now(timezone.utc).isoformat(), **values}), flush=True)


def status_field(value, pattern):
    if value in (None, ""):
        return None
    if isinstance(value, str) and pattern.fullmatch(value):
        return value
    return "unexpected_format"


def subscriber_id(value):
    if isinstance(value, str) and re.fullmatch(r"tel:[^\s]+", value) and len(value) <= 255:
        return value
    return None


def redact_detail(detail, sensitive):
    if not isinstance(detail, str):
        return None
    known_values = {value for value in sensitive if isinstance(value, str) and value}
    for value in sorted(known_values, key=len, reverse=True):
        detail = re.sub(re.escape(value), "[redacted]", detail, flags=re.IGNORECASE)
    detail = re.sub(r"(?i)\btel:[^\s,;\"'<>]+", "[redacted]", detail)
    detail = re.sub(r"(?<![0-9])\+?[0-9](?:[ ()-]*[0-9]){5,}", "[redacted]", detail)
    detail = re.sub(r"\b[A-Za-z0-9_-]{16,}\b", "[redacted]", detail)
    return " ".join(detail.split())[:240]


def trace(stage, operation, sensitive, **context):
    import requests
    from subscriptions.client import ProviderError

    send = requests.post
    observed = {}
    body = {}

    def capture(url, **kwargs):
        nonlocal body
        try:
            response = send(url, **kwargs)
        except requests.RequestException as error:
            observed["transportError"] = type(error).__name__
            raise
        observed["httpStatus"] = response.status_code
        try:
            parsed = response.json()
        except ValueError:
            observed["bodyFormat"] = "non_json"
            return response
        if not isinstance(parsed, dict):
            observed["bodyFormat"] = "json_not_object"
            return response
        body = parsed
        reference = body.get("referenceNo")
        subscriber = body.get("subscriberId")
        observed.update(
            statusCode=status_field(body.get("statusCode"), STATUS_CODE),
            subscriptionStatus=status_field(body.get("subscriptionStatus"), REGISTRATION_STATUS),
            statusDetail=redact_detail(
                body.get("statusDetail"),
                [*sensitive, reference, subscriber, subscriber[4:] if subscriber_id(subscriber) else None],
            ),
            referenceNoPresent=isinstance(reference, str) and bool(reference),
            subscriberIdPresent=subscriber not in (None, ""),
            subscriberIdUsable=subscriber_id(subscriber) is not None,
        )
        return response

    result = None
    with patch.object(requests, "post", new=capture):
        try:
            result = operation()
        except ProviderError as error:
            observed["djangoClientResult"] = (
                error.code if error.code in ("transport_error", "invalid_response")
                else status_field(error.code, STATUS_CODE)
            )
        else:
            observed["djangoClientResult"] = "accepted"
    report(stage, **context, **observed)
    return result, body


def read_local_subscription(phone):
    from django.db import DatabaseError
    from subscriptions.models import Subscription

    try:
        local = Subscription.objects.filter(phone_number=phone).values(
            "status", "provider_registered", "subscriber_id", "user_id",
        ).first()
    except DatabaseError as error:
        report("django_subscription", lookupError=type(error).__name__)
        return None
    report(
        "django_subscription",
        found=local is not None,
        localStatus=local["status"] if local else None,
        providerRegistered=local["provider_registered"] if local else None,
        subscriberIdSaved=bool(local and local["subscriber_id"]),
        studentLinked=bool(local and local["user_id"]),
    )
    return local


def report_callbacks(identifiers):
    from django.db import DatabaseError
    from subscriptions.models import IdeamartEvent

    try:
        events = list(IdeamartEvent.objects.filter(
            kind="subscription", subscriber_id__in=identifiers,
        ).order_by("-received_at").values_list("received_at", "state", "attempts", "payload__status")[:5])
    except DatabaseError as error:
        report("django_subscription_callbacks", lookupError=type(error).__name__)
        return
    report("django_subscription_callbacks", recentMatchingEvents=[
        {
            "receivedAt": received.isoformat(),
            "workerState": state,
            "attempts": attempts,
            "subscriptionStatus": status_field(status, REGISTRATION_STATUS),
        }
        for received, state, attempts, status in events
    ])


def check_status(client, stage, identifiers, sensitive):
    checked = set()
    for source, identifier in identifiers:
        if identifier and identifier not in checked:
            trace(stage, lambda: client.get_status(identifier), sensitive, lookup=source)
            checked.add(identifier)
    return checked


def run_probe(phone, status_only):
    from django.conf import settings
    from subscriptions.client import IdeamartClient

    client = IdeamartClient()
    local = read_local_subscription(phone)
    stored_id = subscriber_id(local["subscriber_id"]) if local else None
    raw_id = f"tel:{phone}"
    identifiers = [("django_subscriber_id", stored_id), ("phone_number", raw_id)]
    sensitive = [
        settings.IDEAMART_APP_ID, settings.IDEAMART_PASSWORD, settings.IDEAMART_CALLBACK_TOKEN,
        phone, f"0{phone[2:]}", f"+{phone}", stored_id, stored_id[4:] if stored_id else None,
    ]
    checked = check_status(client, "getStatus_before", identifiers, sensitive)
    if status_only:
        report_callbacks(checked)
        return

    print("Verifying the PIN can activate carrier registration and any charging configured by Ideamart.", flush=True)
    application_hash = uuid4().hex
    sensitive.append(application_hash)
    requested, _ = trace(
        "otp_request", lambda: client.request_otp(phone, application_hash, MOBILE_METADATA), sensitive,
    )
    if requested:
        reference = str(requested["referenceNo"])
        otp = getpass.getpass("Enter the six-digit Ideamart PIN from this test: ").strip()
        if re.fullmatch(r"[0-9]{6}", otp):
            sensitive.extend((reference, otp))
            _, verified = trace("otp_verify", lambda: client.verify_otp(reference, otp), sensitive)
            returned_id = subscriber_id(verified.get("subscriberId"))
            if verified.get("statusCode") == "S1000" and returned_id:
                identifiers.insert(0, ("otp_verify_subscriber_id", returned_id))
                sensitive.extend((returned_id, returned_id[4:]))
        else:
            report("otp_verify", djangoClientResult="invalid_pin_format", sent=False)
    checked.update(check_status(client, "getStatus_after", identifiers, sensitive))
    report_callbacks(checked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-only", action="store_true", help="Check registration and callback records without sending an OTP.")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("Run in an interactive terminal so PIN input can be hidden.")
    root = Path.cwd()
    if not root.joinpath("manage.py").is_file():
        parser.error("Run from the deployed Django project directory containing manage.py.")
    sys.path.insert(0, str(root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")

    import django

    django.setup()
    from django.conf import settings
    from subscriptions.client import BillingUnavailable, IdeamartClient
    from subscriptions.services import FlowError, normalize_phone

    try:
        IdeamartClient().ensure_configured()
    except BillingUnavailable:
        report("configuration", ready=False, ideamartEnabled=settings.IDEAMART_ENABLED)
        parser.exit(1, "Run with the configuration used by the live web service.\n")
    report("configuration", ready=True, carrierHost=urlsplit(settings.IDEAMART_BASE_URL).hostname,
           testMode="status_only" if args.status_only else "registration_otp")
    try:
        phone = normalize_phone(getpass.getpass("Enter the mobile number to test: "))
    except FlowError:
        parser.exit(1, "Enter a valid Sri Lankan mobile number.\n")
    run_probe(phone, args.status_only)


if __name__ == "__main__":
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        main()
    except getpass.GetPassWarning:
        sys.exit("\nRun in a terminal that supports hidden input.")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nDiagnostic ended.")
