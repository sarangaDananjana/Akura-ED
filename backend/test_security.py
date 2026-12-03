import json
from unittest.mock import patch
from django.core.cache import cache
from django.core.exceptions import DisallowedHost
from django.http import JsonResponse
from django.test import SimpleTestCase, TestCase, RequestFactory, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from .security import AbuseProtectionMiddleware, client_ip
from .throttles import TrustedScopedRateThrottle


@override_settings(ABUSE_PROTECTION_ENABLED=True, ALLOWED_HOSTS=['testserver', 'akuraedu.com'],
                   SECURITY_REQUESTS_PER_MINUTE=100, SECURITY_AUTH_ATTEMPTS_PER_MINUTE=2,
                   SECURITY_ACCOUNT_ATTEMPTS_PER_HOUR=2)
class AbuseProtectionTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.reached = 0
        def view(request):
            self.reached += 1
            return JsonResponse({'ok': True})
        self.middleware = AbuseProtectionMiddleware(view)

    def tearDown(self):
        cache.clear()

    def login(self, ip='192.0.2.1', username='student', **headers):
        return self.factory.post('/api/users/auth/login/', json.dumps({'username': username, 'password': 'wrong'}),
                                 content_type='application/json', REMOTE_ADDR=ip, **headers)

    def test_login_flood_stops_before_password_verification(self):
        self.assertEqual(self.middleware(self.login()).status_code, 200)
        self.assertEqual(self.middleware(self.login()).status_code, 200)
        response = self.middleware(self.login())
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        self.assertEqual(self.reached, 2)

    def test_rotating_ips_cannot_bypass_account_budget(self):
        for ip in ('192.0.2.1', '192.0.2.2'):
            self.assertEqual(self.middleware(self.login(ip)).status_code, 200)
        self.assertEqual(self.middleware(self.login('192.0.2.3', username='STUDENT')).status_code, 429)

    def test_spoofed_forwarded_headers_do_not_bypass_ip_limit(self):
        for number in range(3):
            response = self.middleware(self.login(username=f'user{number}', HTTP_X_REAL_IP=f'198.51.100.{number}',
                                                   HTTP_X_FORWARDED_FOR=f'198.51.100.{number}'))
        self.assertEqual(response.status_code, 429)

    @override_settings(SECURITY_TRUSTED_PROXY_CIDRS=['127.0.0.1/32'])
    def test_real_ip_is_used_only_for_configured_proxy(self):
        self.assertEqual(client_ip(self.login('127.0.0.1', HTTP_X_REAL_IP='198.51.100.1')), '198.51.100.1')
        self.assertEqual(client_ip(self.login('192.0.2.1', HTTP_X_REAL_IP='198.51.100.1')), '192.0.2.1')
        throttle = TrustedScopedRateThrottle()
        self.assertEqual(throttle.get_ident(self.login('127.0.0.1', HTTP_X_REAL_IP='198.51.100.1')), '198.51.100.1')
        self.assertEqual(throttle.get_ident(self.login('192.0.2.1', HTTP_X_REAL_IP='198.51.100.1')), '192.0.2.1')

    def test_host_poisoning_scan_paths_and_oversized_auth_bodies_are_rejected(self):
        with self.assertRaises(DisallowedHost):
            self.middleware(self.factory.get('/', HTTP_HOST='attacker.example'))
        for path in ('/.env', '/wp-login.php', '/media/upload.aspx'):
            self.assertEqual(self.middleware(self.factory.get(path)).status_code, 404)
        response = self.middleware(self.factory.post('/api/users/auth/login/', 'x' * 70000, content_type='application/json'))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.reached, 0)

    @override_settings(SECURITY_REQUESTS_PER_MINUTE=2)
    def test_general_request_flood_is_limited(self):
        for _ in range(3):
            response = self.middleware(self.factory.get('/api/learning/courses/', REMOTE_ADDR='192.0.2.1'))
        self.assertEqual(response.status_code, 429)


class PasswordRecoverySecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username='recover-student', password='A-very-strong-password-91', phone_number='0771234567')
        self.client = APIClient()

    def tearDown(self):
        cache.clear()

    def request_code(self):
        with patch('users.views.generate_otp_code', return_value='123456'), patch('users.views.send_otp_sms', return_value=True):
            return self.client.post('/api/users/auth/forgot-password/', {'username': self.user.username, 'phone_number': self.user.phone_number}, format='json')

    def test_otp_is_hashed_rate_limited_and_single_use(self):
        self.assertEqual(self.request_code().status_code, 200)
        record = cache.get(f'password_reset_otp_{self.user.username}')
        self.assertNotIn('123456', str(record))
        self.assertEqual(self.request_code().status_code, 429)
        data = {'username': self.user.username, 'otp': '123456', 'new_password': 'Unique-new-password-921'}
        self.assertEqual(self.client.post('/api/users/auth/reset-password/', data, format='json').status_code, 200)
        self.assertEqual(self.client.post('/api/users/auth/reset-password/', data, format='json').status_code, 400)

    def test_five_wrong_codes_invalidate_the_challenge(self):
        self.request_code()
        for _ in range(5):
            self.assertEqual(self.client.post('/api/users/auth/reset-password/', {
                'username': self.user.username, 'otp': '000000', 'new_password': 'Unique-new-password-921'}, format='json').status_code, 400)
        self.assertIsNone(cache.get(f'password_reset_otp_{self.user.username}'))

    def test_unknown_accounts_are_not_disclosed(self):
        known = self.request_code()
        unknown = self.client.post('/api/users/auth/forgot-password/', {'username': 'does-not-exist', 'phone_number': '0771234567'}, format='json')
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known.data, unknown.data)

    def test_failed_sms_does_not_disclose_account_existence(self):
        with patch('users.views.send_otp_sms', return_value=False):
            known = self.client.post('/api/users/auth/forgot-password/', {'username': self.user.username, 'phone_number': self.user.phone_number}, format='json')
        unknown = self.client.post('/api/users/auth/forgot-password/', {'username': 'does-not-exist', 'phone_number': '0771234567'}, format='json')
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known.data, unknown.data)

    def test_response_headers_block_framing_and_external_form_submission(self):
        response = self.client.get('/api/subscriptions/plan/')
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertIn("form-action 'self'", response['Content-Security-Policy'])
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
