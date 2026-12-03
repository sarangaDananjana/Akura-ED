# Protecting akuraedu.com from password guessing

Repeated guesses against a login are a brute-force or credential-stuffing attack.
Phishing tricks a person into revealing a password or OTP; request limits reduce
automated guessing, but cannot stop someone voluntarily entering credentials into
an attacker's website. This update is local code and deployment configuration. It
has not changed the running public server or established whether it was compromised.

## Protections in this update

- Django rejects unknown Host headers, common scan paths, oversized authentication
  bodies and unsupported tunnel/trace methods before reaching a view.
- HTTP traffic has a configurable per-IP budget (600 requests/minute by default).
  Login, registration, recovery and OTP attempts have a 10/minute IP budget plus
  30/hour for each account, even when the attacker changes IP addresses. The limits
  return HTTP 429 with Retry-After and expire automatically. These are request
  budgets, not permanent account lockouts.
- Production uses Redis atomic add/increment operations across Gunicorn workers.
  Compose includes a private Redis service without a published port. Standalone
  production must supply REDIS_URL; startup rejects a missing shared cache.
- Carrier payment checks are limited to 6/minute per authenticated user and retries
  to 3/minute, in addition to the existing OTP limits and payment idempotency.
- Forwarded identity headers are trusted only from configured proxy CIDRs.
  Client-supplied X-Forwarded-For cannot create a fresh identity for the Django
  limits. In the proxy, X-Real-IP must be overwritten with the actual remote IP.
- Production defaults turn debug off, require a private signing key, restrict
  hosts/browser origins, protect session/CSRF cookies and prohibit framing,
  external form submissions and injected base URLs. The CSP deliberately preserves
  existing admin scripts rather than breaking them with an untested script policy.
- Recovery codes use a cryptographically secure generator and keyed hashes.
  Five failed attempts invalidate a code; the lifetime stays five minutes, and
  successful reset is single-use. Recovery responses do not disclose whether the
  username/phone combination exists. New recovery passwords pass Django validators.
- The container runs bounded Gunicorn workers, recycles workers, and applies existing
  migrations rather than generating migrations or starting runserver in production.

## Apply to the public server

1. Back up the database and existing Nginx configuration. Deploy the reviewed backend
   source and install requirements. Keep the existing private SECRET_KEY; if it is
   compromised, rotate it deliberately because that signs existing JWTs/sessions.
2. Use the included Docker Compose Redis service, or configure a private Redis
   instance and REDIS_URL. Do not expose Redis, PostgreSQL or MongoDB publicly.
   Copy the security settings from .env.example, replacing placeholder values.
3. Identify the actual reverse-proxy peer IP seen in Django's REMOTE_ADDR and set
   SECURITY_TRUSTED_PROXY_CIDRS to only that proxy. A Docker bridge gateway may differ
   from 127.0.0.1. Do not trust all networks or arbitrary incoming forwarded headers.
4. Install deploy/nginx/akura-limits.conf into Nginx's http context. Include
   deploy/nginx/akura-protection.conf inside the existing HTTPS server block for
   akuraedu.com, retaining the certificate paths, HTTP-to-HTTPS redirect and static/
   media locations. Add the proxy headers documented in that include. If a CDN is
   in front, configure real_ip only for that CDN's published address ranges first.
5. Validate before reloading: `sudo nginx -t`. Only if it passes, run
   `sudo systemctl reload nginx`. Rebuild/restart the backend. The Nginx includes are
   reviewable configuration snippets; Nginx is unavailable on this PC, so they have
   not been syntax-tested against the live server's configuration.
6. Test with a staging account: repeated bad passwords should return 429, a real
   login should work, token refresh should work, OTP should retain its cooldown, and
   normal catalogue use should work. Check that requests from two clients have
   distinct client IPs before using tight IP limits behind a proxy.

Edge limits are essential: Django can only reject a request after it reaches the
application. A CDN/WAF, connection limits and Nginx protect the origin from traffic
that would otherwise consume workers. Tune limits for real traffic, especially
schools or mobile networks where multiple people may share an IP. If the Redis
service is unavailable, restore it; do not disable the shared limiter as a permanent
workaround.

## Prevent future incidents

- Use unique, randomly generated passwords for admin, hosting, domain/DNS and email.
  A password manager prevents reuse. Enable MFA on the hosting, registrar and email
  accounts; place the Django admin behind a VPN/IP allowlist or an MFA access gateway.
- For SSH, use keys, disable password authentication and direct root login, and
  restrict SSH to your trusted IP/VPN. Confirm a working key session before changing
  SSH settings so you do not lock yourself out. Add Fail2ban for repeated SSH failures.
- Expose only necessary public ports (normally HTTPS/HTTP and restricted SSH).
  Keep application, database and cache ports private. Apply OS, Nginx and Python
  dependency updates regularly and keep tested, offline backups.
- Monitor failed logins, 429 spikes, CPU/memory, disk usage and unusual outbound
  traffic. Alert on successful admin logins from unfamiliar locations. Avoid logging
  passwords, OTPs, bearer tokens or provider credentials.
- Never enter a password or OTP into a look-alike domain. Access admin through a
  saved trusted URL and keep its certificate valid. Support should never ask students
  to send their passwords or codes.

If logs show a successful attacker login, uploaded phishing pages, unknown SSH keys
or unknown processes, isolate the host and investigate. Rotate exposed credentials,
review administrator accounts and scheduled jobs, and rebuild from a trusted image
if integrity is uncertain. A new limiter does not remove existing malware.

## Verification

`python manage.py test backend.test_security subscriptions users learning.test_study learning.test_free_access --settings=backend.local_settings --noinput`

These tests cover limits before view execution, account budgets across rotating
IPs, forged forwarding headers, invalid hosts, oversized bodies, OTP hashing,
attempt limits and single-use resets, response headers, and free/paid content access.
