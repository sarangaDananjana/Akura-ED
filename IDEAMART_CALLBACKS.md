# Ideamart callback URLs

Use these **HTTPS POST** URLs after deploying the updated backend:

| Ideamart portal field | URL |
| --- | --- |
| Message Receiving URL (enable SMS MO) | `https://www.akuraedu.com/webhooks/ideamart/sms-mo?token=YOUR_CALLBACK_TOKEN` |
| Charging Notification URL | `https://www.akuraedu.com/webhooks/ideamart/charging?token=YOUR_CALLBACK_TOKEN` |
| Subscription Notification URL | `https://www.akuraedu.com/webhooks/ideamart/subscription?token=YOUR_CALLBACK_TOKEN` |

Replace `YOUR_CALLBACK_TOKEN` with the URL-encoded backend `IDEAMART_CALLBACK_TOKEN`.
Set `IDEAMART_APP_ID` to your provisioned application. Keep both the callback token
and application password out of Flutter. Trailing-slash URLs also accept POST
directly. Gateways supporting headers can send `X-Ideamart-Callback-Token` instead
of the query parameter. Exclude query strings from proxy access logs for these paths.

Deploy these routes behind the existing `www.akuraedu.com` HTTPS proxy before configuring them in the portal.

## Deploy and keep the worker running

```sh
python manage.py migrate
python manage.py check
python manage.py process_ideamart_events --watch
```

Docker Compose includes a `callbacks` service sharing the web database/environment.
Without Compose, run the worker under your process manager. A scheduled single pass
uses `python manage.py process_ideamart_events`. The existing billing worker remains
necessary for daily renewals and retrying provider cancellations after SMS opt-outs.
Ensure `/webhooks/ideamart/` is proxied to Django and provider POSTs can reach it.

`IDEAMART_CALLBACK_IPS` optionally restricts peer addresses using `REMOTE_ADDR`.
Confirm which peer Django sees behind your reverse proxy before enabling it.
Do not assume forwarded headers bypass this check. Set `IDEAMART_SMS_KEYWORD` to
your provisioned keyword to recognize messages such as `PODDA STOP`.

Local verification:

```powershell
.\.venv-codex\Scripts\python.exe manage.py migrate --settings=backend.local_settings
.\.venv-codex\Scripts\python.exe manage.py process_ideamart_events --settings=backend.local_settings
.\.venv-codex\Scripts\python.exe manage.py test subscriptions --settings=backend.local_settings --noinput
```

## Behaviour

Accepted JSON is durably saved to the inbox, then acknowledged promptly:

```json
{"statusCode":"S1000","statusDetail":"Success"}
```

No provider request, debit, or entitlement update runs in the callback request.
A database failure returns an error so the provider can retry. Invalid credentials,
malformed JSON and missing essential fields are rejected. Extra/null optional fields
are tolerated. The exact `tel:` identifier is retained, including masked tokens.

- **SMS MO:** deduplicates by application and `requestId`, retains incoming text,
  and recognizes case-insensitive `STOP`, `UNSUB`, `UNSUBSCRIBE`, `OFF`, and a
  configured keyword followed by those commands. Opt-out stops renewal and retains
  already paid access. Ordinary SMS leaves billing consent and payments alone.
  The documented sample without `applicationId` uses the configured app identified by the callback token.
- **Charging:** matches `externalTrxId` to an existing local charge and checks the
  exact subscriber. `S1000` requires an internal gateway reference that does not
  conflict with the charge. Definitive rejections record failure. Ambiguous outcomes stay held
  until matching confirmation or reconciliation. Each billing period is credited once.
- **Subscription:** stores frequency and valid provider timestamps. Stale events
  cannot override newer lifecycle states. `UNREGISTERED` stops renewal; `REGISTERED`
  records registration without granting payment or fresh consent. `PENDING`/`CHARGE`
  do not prove payment. Timestamped events deduplicate; timestamp-free events apply
  state transitions safely so later register/unregister/register cycles still work.
  Invalid timestamps are retained as supplied and use receipt order.

Failures roll back business effects and retry with backoff. Missing subscriber
mappings/charges remain pending. Inspect `Ideamart events` in Django admin for
pending/processed/ignored states, attempts and retained payloads. Apply the existing
data retention policy to this inbox. The previous subscription callback under
`/api/subscriptions/provider/notifications/<token>/` remains compatible; configure
the new subscription URL for this stream to avoid mixing both implementations.

Local tests use mocked provider requests. Live carrier delivery requires provisioning.

Official references checked on 19 November 2026:

- [SMS receive service](https://docs.ideamart.io/developer-docs/sms-api/)
- [Charging transaction fields](https://docs.ideamart.io/developer-docs/charging-api/)
- [Subscription notifications](https://docs.ideamart.io/developer-docs/subscription-api/)

The public charging page describes direct-debit request/response fields, rather
than a separate callback contract. This receiver accepts the notification payload
supplied for your provisioning; confirm delivery is enabled for your application
and operator in the portal.
