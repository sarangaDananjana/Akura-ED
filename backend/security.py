"""Early, shared-cache request limits for public HTTP and authentication routes."""
import hashlib
import ipaddress
import json
import time
from urllib.parse import parse_qs
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse


def client_ip(request):
    peer = request.META.get('REMOTE_ADDR', '')
    try:
        address = ipaddress.ip_address(peer)
        trusted = any(address in ipaddress.ip_network(cidr) for cidr in settings.SECURITY_TRUSTED_PROXY_CIDRS)
        if trusted:
            forwarded = request.META.get('HTTP_X_REAL_IP', '')
            if forwarded:
                return str(ipaddress.ip_address(forwarded))
        return str(address)
    except ValueError:
        return peer or 'unknown'


def consume(key, limit, seconds):
    """Cache add/incr are atomic on Redis; keys contain no phone numbers/passwords."""
    now = int(time.time())
    bucket = now // seconds
    digest = hashlib.sha256(key.encode()).hexdigest()
    cache_key = f'abuse:{bucket}:{seconds}:{digest}'
    if cache.add(cache_key, 1, timeout=seconds + 1):
        count = 1
    else:
        try:
            count = cache.incr(cache_key)
        except ValueError:
            cache.add(cache_key, 1, timeout=seconds + 1)
            count = cache.get(cache_key, 1)
    return count <= limit, seconds - now % seconds


def limited_response(wait):
    response = JsonResponse({'detail': 'Too many attempts. Please wait and try again.'}, status=429)
    response['Retry-After'] = str(wait)
    response['Cache-Control'] = 'no-store'
    return response


class AbuseProtectionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Validate Host before parsing a body, touching the cache or loading a view.
        request.get_host()
        if not settings.ABUSE_PROTECTION_ENABLED:
            return self.get_response(request)
        path = request.path.lower()
        if any(segment.startswith('.') for segment in path.split('/') if segment) or path.endswith(('.php', '.asp', '.aspx')):
            return JsonResponse({'detail': 'Not found.'}, status=404)
        if request.method in ('TRACE', 'CONNECT'):
            return JsonResponse({'detail': 'Method not allowed.'}, status=405)
        try:
            size = int(request.META.get('CONTENT_LENGTH') or 0)
        except ValueError:
            return JsonResponse({'detail': 'Invalid request.'}, status=400)
        is_auth_body = ('/auth/' in path and path != '/api/users/auth/me/') or '/otp/' in path
        body_limit = settings.SECURITY_AUTH_BODY_LIMIT if is_auth_body else settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        if size > body_limit:
            return JsonResponse({'detail': 'Request body is too large.'}, status=413)
        ip = client_ip(request)
        if not path.startswith(('/static/', '/media/')):
            allowed, wait = consume(f'http:{ip}', settings.SECURITY_REQUESTS_PER_MINUTE, 60)
            if not allowed:
                return limited_response(wait)
        sensitive = request.method == 'POST' and (
            path in ('/api/users/auth/login/', '/api/users/auth/register/',
                     '/api/users/auth/forgot-password/', '/api/users/auth/reset-password/',
                     '/django-admin/login/', '/delete-account/') or '/subscriptions/otp/' in path
        )
        if sensitive:
            allowed, wait = consume(f'auth-ip:{ip}', settings.SECURITY_AUTH_ATTEMPTS_PER_MINUTE, 60)
            if not allowed:
                return limited_response(wait)
            if len(request.body) > settings.SECURITY_AUTH_BODY_LIMIT:
                return JsonResponse({'detail': 'Request body is too large.'}, status=413)
            try:
                if request.content_type == 'application/json':
                    payload = json.loads(request.body or b'{}')
                else:
                    payload = {key: values[0] for key, values in parse_qs(request.body.decode()).items()}
            except (ValueError, UnicodeDecodeError):
                payload = {}
            if isinstance(payload, dict):
                account = str(payload.get('username') or payload.get('phone_number') or payload.get('challenge_id') or '').strip().casefold()
                if account:
                    allowed, wait = consume(f'auth-account:{path}:{account}', settings.SECURITY_ACCOUNT_ATTEMPTS_PER_HOUR, 3600)
                    if not allowed:
                        return limited_response(wait)
        return self.get_response(request)


class BrowserSecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault('Referrer-Policy', 'same-origin')
        response.setdefault('X-Content-Type-Options', 'nosniff')
        response.setdefault('X-Frame-Options', 'DENY')
        response.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
        # External assets/scripts in the existing admin require their current policy;
        # these directives forbid injected base URLs and off-origin form submissions.
        response.setdefault('Content-Security-Policy', "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'")
        return response
