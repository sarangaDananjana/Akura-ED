"""Development on this PC, with an isolated database and no external billing."""

from .settings import *

DEBUG = True
ABUSE_PROTECTION_ENABLED = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECRET_KEY = 'django-insecure-akura-local-development-only-do-not-deploy-this-key'
ALLOWED_HOSTS = ['localhost', '127.0.0.1', '10.0.2.2', '[::1]']
(BASE_DIR / '.local').mkdir(exist_ok=True)
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': BASE_DIR / '.local' / 'development.sqlite3'}}
MEDIA_ROOT = BASE_DIR / '.local' / 'media'
IDEAMART_ENABLED = False

# These legacy integrations read environment variables directly in their views.
os.environ['MONGO_URI'] = ''
os.environ['TEXT_LK_API_KEY'] = ''
