# Exam පොඩ්ඩා · Ideamart daily subscription

Podda + costs **LKR 8.00 per day**. The backend requests the first CaaS debit after phone verification and renews daily until cancellation. Each confirmed debit grants 24 hours of paid learning access.

## Provider configuration

Merge the Ideamart keys from `.env.example` into the existing backend environment on the server. Docker Compose reads the server's `.env`; a deployment without Compose must export the same settings through its process manager. Keep credentials in the backend environment. `IDEAMART_ENABLED=False` prevents outbound provider requests.

Use the approved server's static outbound IP for OTP, SMS, subscription and CaaS requests. Verify the limited-production SIM and CaaS permissions in the Ideamart approval. The native app receives the masked display number while Django retains the provider subscriber identifier.

Before enabling billing, confirm that Ideamart approved **app-managed LKR 8 direct debit** and that the carrier's automatic recurring charge is off. If the carrier deducts the daily fee automatically, keep this integration disabled and obtain the provider's payment-confirmation contract for that mode. OTP verification registers the subscriber in either case.

Set these values:

```dotenv
IDEAMART_ENABLED=False
IDEAMART_BASE_URL=https://api.ideamart.io
IDEAMART_APP_ID=YOUR_IDEAMART_APPLICATION_ID
IDEAMART_PASSWORD=YOUR_IDEAMART_APPLICATION_PASSWORD
IDEAMART_APP_CODE=com.akura.examPodda
IDEAMART_WEB_APP_CODE=https://www.akuraedu.com/
IDEAMART_CALLBACK_TOKEN=YOUR_LONG_RANDOM_CALLBACK_SECRET
IDEAMART_CALLBACK_IPS=
IDEAMART_ACCOUNT_ID=
IDEAMART_DAILY_AMOUNT=8.00
```

Set `IDEAMART_ACCOUNT_ID` if Ideamart supplied an account identifier for the mobile payment instrument. The Android release package is `com.akura.examPodda`. Debug builds use the `.dev` suffix.

Configure the HTTPS SMS MO, charging and subscription notification URLs using [IDEAMART_CALLBACKS.md](IDEAMART_CALLBACKS.md). Use the same callback token in the server environment and portal.

## Deploy the backend first

On the approved server, deploy the backend with billing disabled. For the existing Compose setup:

```sh
docker compose up -d --build web billing callbacks
docker compose exec -T web python manage.py check
curl --fail --silent --show-error https://www.akuraedu.com/api/subscriptions/plan/
```

The web service applies migrations at startup. The plan endpoint should return `"amount":"8.00"` and `"version":"daily-lkr-8.00-v1"`. Open `https://www.akuraedu.com/subscription-terms/` and check the price in English and Sinhala. A 404 means this release is not serving that path yet. For deployments without Compose, install the requirements and apply migrations explicitly:

```powershell
python manage.py migrate
python manage.py check
```

The new tables store subscriptions, OTP challenges, transaction outcomes, notifications, quiz sessions, daily XP credit, reviews and monthly gardens. Existing users, content and historical enrollment records are retained.

The Compose file now has a dedicated `billing` service. It runs `run_ideamart_billing` every five minutes and uses the same database and environment as the web service. When running without Compose, schedule this command every five minutes or run the persistent worker:

```powershell
python manage.py process_ideamart_billing
python manage.py run_ideamart_billing --interval 300
```

After confirming the provisioning mode and callbacks, set `IDEAMART_ENABLED=True` on that server and recreate `web`, `billing` and `callbacks` so they load the new environment. The scheduler reserves each attempt in the database before sending a request, and renews only accounts with current consent for the configured tariff.

```sh
docker compose up -d --no-deps --force-recreate web billing callbacks
docker compose exec -T web python manage.py shell -c 'from subscriptions.client import IdeamartClient; IdeamartClient().ensure_configured(); print("Ideamart configuration loaded")'
```

That configuration check makes no provider request. To test from the app, use an approved SIM and the Android build pointing to `https://www.akuraedu.com/api/`. Request and verify an OTP, check that payment history shows one confirmed LKR 8 debit, then sign in again and verify that the same single debit is listed. To test renewal, check for one new confirmed debit after the next billing time. Cancel renewal and check that the paid-through time is retained. In `docker compose logs web billing`, provider codes `E1303` and `E1381` refer to the server IP and `E1343` refers to the mobile number.

Only eligible renewals count toward a worker batch. Payments awaiting confirmation, payments held for reconciliation, and failed attempts still in their retry cooldown do not delay other subscribers. The worker retries network cancellations in order of their last attempt so an unavailable subscriber does not block later cancellations.

## Authentication and charging behavior

1. The app uses `/api/subscriptions/otp/entry/request/` for phone entry. The challenge verifies carrier registration and grants free learning access. It carries no billing consent and initiates no debit. Learners can later open Podda +, review the daily price, and confirm a separate activation code.
2. Django sends `/subscription/otp/request` and saves `referenceNo` on the OTP challenge linked to the phone subscription. Flutter receives the challenge ID. Django combines the stored reference with the PIN for `/subscription/otp/verify` and saves the returned subscriber ID.
3. Django posts `/subscription/getStatus` with the stored subscriber ID. Verified students can browse the app with any carrier status except `PENDING` and `UNREGISTERED`. This includes `INITIAL CHARGING PENDING`. If Ideamart still reports `PENDING` after PIN acceptance, the OTP screen automatically retries the status check twice using the same challenge. Flashcards and quizzes require `REGISTERED`. Eligible free lessons are available to registered students, and a confirmed payment unlocks paid lessons.
4. A due charge uses `/caas/direct/debit` with a unique 32-character `externalTrxId`, `amount: "8.00"`, `currency: "LKR"`, and `paymentInstrument: "MobileAccount"`.
5. Only `S1000` with the matching external transaction ID and an internal transaction ID grants paid access.
6. Further sign-ins within the paid period do not debit again. The server worker handles future daily renewals.

### Returning phone sign-in

Use the same phone entry screen to return to a linked account. Django checks `/subscription/getStatus` before sending a five-minute sign-in code via Ideamart `/sms/send`. It checks registration again after the code is verified. A valid code issues new access and refresh tokens for the same linked account and preserves its paid period. The app also checks current carrier status when it restores a saved session.

Ideamart's registration OTP endpoint returns `E1351` for an already registered number. Django checks the status and uses Ideamart SMS sign-in. The SMS request uses the stored subscriber ID when present and the mobile number for older records with a missing ID. The provisioning must allow the recipient address format and outbound SMS. Use **Get subscription help** to recover the subscriber ID for billing.

Deploy the updated backend before distributing the updated Flutter app. On Compose, `docker compose up -d --build web billing callbacks` runs migrations at web startup. For a registration that remains pending, confirm webhook delivery in the portal and check the provider response code in the backend log. Share only the status code and registration status when troubleshooting.

Registration challenges expire locally after ten minutes and returning-user codes after five minutes. Both permit three attempts. The phone cooldown is one minute. Sinhala and English error messages are selected from the app's language header.

## Cancel, failed payments and uncertain outcomes

Cancellation immediately stops app-managed renewal and calls `/subscription/send` with version `1.0`, action `0`, and the stored subscriber ID. Django records `UNREGISTERED` once Ideamart confirms it and retains any paid-through date. If the network cancellation cannot be confirmed, the worker retries while app-managed charges remain stopped. Signing out alone does not cancel a plan.

A definitive failed debit can be retried after the configured delay, or through the student's explicit retry action after the one-minute cooldown. A timeout, mismatched confirmation or interrupted worker creates an **unknown** transaction. Unknown transactions are never automatically sent again: CaaS may have completed the original debit.

Existing LKR 6 consent cannot renew at LKR 8. The app offers the new tariff and requires a fresh OTP confirmation. Paid access and transaction history remain available through the original paid period. Any unresolved debit still needs reconciliation before a new attempt.

Use the Ideamart transaction record or provider support to establish the outcome. Then record the confirmed result without calling the debit API again:

```powershell
python manage.py reconcile_ideamart_charge --external-id YOUR_TRANSACTION_ID --outcome succeeded --internal-id YOUR_PROVIDER_TRANSACTION_ID --evidence "YOUR_PROVIDER_CONFIRMATION_REFERENCE"
python manage.py reconcile_ideamart_charge --external-id YOUR_TRANSACTION_ID --outcome failed --evidence "YOUR_PROVIDER_CONFIRMATION_REFERENCE"
```

Subscription `REGISTERED` or `CHARGE` notifications alone do not prove that a particular CaaS debit succeeded. The application shows a payment reference and help action while an uncertain payment is being reconciled.

## Existing accounts and progress

Student sign-in uses phone OTP. Existing students with a verified subscription link keep the same user ID and study history. If an older account needs to be linked, verify ownership and the matching subscriber ID with support before moving data. Teachers and administrators use their existing web login.

If the existing deployment has Mongo progress, set its `MONGO_URI` and run the idempotent importer after migrations:

```powershell
python manage.py import_legacy_progress
```

The importer preserves quiz history, card review state and recognized monthly garden levels; it does not grant subscription access or convert old purchase records into verified payments. Old garden data records claimed growth, not every unspent local point. The app retains local garden progress when the server has a lower level, and retry queues remain available for reconnection.

The Flutter database migration preserves existing tables and scopes reviews and offline queues by account. Known signed-in accounts migrate the previous local counters and review state. Unattributed historical queues are retained rather than assigned to another user.

## Local development

Local settings use a separate SQLite database and force provider billing off:

```powershell
python manage.py migrate --settings=backend.local_settings
python manage.py runserver 0.0.0.0:8000 --settings=backend.local_settings
```

The standalone debug preview in the Flutter project uses explicitly labeled sample lessons, requires no backend and sends no SMS or charges. It is separate from provider testing; the provider calls above were checked with mocked responses, not live credentials.

## Official references

- [CaaS charging](https://docs.ideamart.io/developer-docs/charging-api/)
- [OTP request and verification](https://docs.ideamart.io/developer-docs/otp-api/)
- [Subscription lifecycle and notifications](https://docs.ideamart.io/developer-docs/subscription-api/)
- [SMS send API](https://docs.ideamart.io/developer-docs/sms-api/)

## Payment checker and access cues (9 November 2026)

The app calls `POST /api/subscriptions/check-payment/` for the student's Check
payment status action. The backend calls `/subscription/getStatus` for a mapped
subscriber and returns `provider_subscription_status`, `provider_registered`,
`has_access`, and the existing confirmed `paid_through`. An UNREGISTERED response
stops renewal while preserving the rest of an already-paid period. REGISTERED
updates registration only; it does not enable renewal without existing consent.
PENDING and CHARGE do not prove a successful daily debit. The checker never charges.

The current documentation provides subscription status and CaaS query balance/direct
debit. Query balance reports available mobile balance, not whether today's debit
succeeded. It is not used to grant access. This implementation uses the existing
app-managed 24-hour paid periods and accepts only matching successful direct-debit
confirmation. No transaction-status lookup for an uncertain CaaS payment is
documented by those APIs; keep the existing reconciliation workflow for unknown
outcomes. The user's Retry payment action remains separate and idempotent.

The current free tier allows authenticated students to use free lessons and earned
progress. Paid lessons, paid question/card content and premium teacher questions
remain restricted until a current payment is confirmed. Subscription management,
payment history, sign-out, and account recovery are still available. Staff access
remains explicitly server-authorized through `access_exempt`.

References verified against https://docs.ideamart.io/:

- https://docs.ideamart.io/developer-docs/subscription-api/#subscription-status-service
- https://docs.ideamart.io/developer-docs/subscription-api/#subscription-status-response-parameters
- https://docs.ideamart.io/developer-docs/charging-api/#query-balance
- https://docs.ideamart.io/developer-docs/charging-api/#more-information-on-direct-debit

The new `subscriptions.test_payment_access` suite exercises expired access,
registration-versus-payment distinctions, cancellation, invalid statuses,
authentication, and a status check that makes no debit.

## Podda +, registration and free lessons

The membership is named Podda +. Subcourses marked is_free are available without paid access.
Server queries and quiz/review submissions enforce that permission, including
offline submissions and guessing another lesson's ID.

The snapshot includes payment_issue. A failed CaaS transaction with E1378 means
insufficient balance and triggers the top recharge notice. Other failures do not
claim a particular account balance. REGISTERED does not prove payment.

Provider response-code source verified on 9 November:
https://docs.ideamart.io/developer-docs/response-codes/#complete-error-codes-list

Production rate limits and proxy/client-IP configuration are in SERVER_SECURITY.md.


## Three callback routes (19 November 2026)

See [IDEAMART_CALLBACKS.md](IDEAMART_CALLBACKS.md) for the confirmed www.akuraedu.com
SMS MO, charging and subscription URLs, durable inbox worker, authentication,
deployment and test coverage. Configure these new URLs when provisioning.
