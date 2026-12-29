SECRET_KEY = "tavrego-django-tests-only-" + "x" * 40
DEBUG = False
USE_TZ = True
ROOT_URLCONF = "tests.urls"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
INSTALLED_APPS = ["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "tavrego_django", "tests.contract_app"]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.csrf.CsrfViewMiddleware",
              "django.contrib.auth.middleware.AuthenticationMiddleware"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TAVREGO_APP_ID = "northwind"
TAVREGO_ENVIRONMENT = "production"
TAVREGO_CONNECTOR_KEY = "k" * 64
TAVREGO_ALLOWED_ORIGINS = ["https://app.example"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
