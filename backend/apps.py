from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
import sys


class BackendSecurityConfig(AppConfig):
    name = 'backend'
    verbose_name = 'Backend security'

    def ready(self):
        if not settings.DEBUG and (not settings.SECRET_KEY or settings.SECRET_KEY.startswith(('django-insecure-', 'YOUR_', 'PLACEHOLDER'))):
            raise ImproperlyConfigured('Set a private SECRET_KEY before starting production. Use backend.local_settings for local development.')
        if not settings.DEBUG and settings.ABUSE_PROTECTION_ENABLED and not settings.REDIS_URL and 'test' not in sys.argv:
            raise ImproperlyConfigured('Set REDIS_URL for shared production rate limits, or use the included Docker Compose Redis service.')
        if not settings.DEBUG and settings.DATABASES['default']['ENGINE'].endswith('postgresql') and not settings.DATABASES['default'].get('PASSWORD'):
            raise ImproperlyConfigured('Set DB_PASSWORD for the production database.')
