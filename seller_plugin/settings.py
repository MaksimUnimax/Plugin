"""Settings for the Plugin cabinet."""

import os
from urllib.parse import urlsplit

SECRET_KEY = os.environ["PLUGIN_DJANGO_SECRET"]
ALLOWED_HOSTS = os.environ.get("PLUGIN_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
ROOT_URLCONF = "seller_plugin.urls"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "cabinet"
LOGOUT_REDIRECT_URL = "login"

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "seller_plugin",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
}]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ["PLUGIN_DB_PATH"],
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 30},
    }
}

# Local HTTP is limited to the loopback stage. The default requires HTTPS.
LOCAL_STAGE = os.environ.get("PLUGIN_LOOPBACK_STAGE") == "1"
if LOCAL_STAGE and set(ALLOWED_HOSTS) - {"localhost", "127.0.0.1", "[::1]"}:
    raise ValueError("The HTTP test cabinet accepts only loopback hosts")
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not LOCAL_STAGE
SECURE_SSL_REDIRECT = not LOCAL_STAGE
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 8 * 60 * 60
LANGUAGE_CODE = "ru"
USE_TZ = True
TIME_ZONE = "Asia/Almaty"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_RESET_TIMEOUT = 3600
CUSTOMER_SIGNUP_ENABLED = os.environ.get("PLUGIN_CUSTOMER_SIGNUP_ENABLED") == "1"
PUBLIC_ORIGIN = os.environ.get("PLUGIN_PUBLIC_ORIGIN", "").rstrip("/")
DEFAULT_FROM_EMAIL = os.environ.get("PLUGIN_FROM_EMAIL", "no-reply@plugin.invalid")
SANDBOX_SOCKET = os.environ.get("PLUGIN_SANDBOX_SOCKET", "")
EPAY_STAGE_ENABLED = LOCAL_STAGE and os.environ.get("PLUGIN_EPAY_STAGE_ENABLED") == "1"
if EPAY_STAGE_ENABLED:
    EPAY_STAGE_PLAN = os.environ["PLUGIN_EPAY_STAGE_PLAN"]
    EPAY_STAGE_CLIENT_ID = os.environ["PLUGIN_EPAY_STAGE_CLIENT_ID"]
    EPAY_STAGE_CLIENT_SECRET = os.environ["PLUGIN_EPAY_STAGE_CLIENT_SECRET"]
    EPAY_STAGE_TERMINAL = os.environ["PLUGIN_EPAY_STAGE_TERMINAL"]
    EPAY_STAGE_SHOP = os.environ["PLUGIN_EPAY_STAGE_SHOP"]
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "safe_account_links": {"()": "seller_plugin.logging_filters.RedactAccountLinks"},
    },
    "handlers": {
        "safe_server": {"class": "logging.StreamHandler", "filters": ["safe_account_links"]},
    },
    "loggers": {
        "django.server": {"handlers": ["safe_server"], "level": "INFO", "propagate": False},
        "django.request": {"filters": ["safe_account_links"]},
    },
}

if CUSTOMER_SIGNUP_ENABLED:
    public_url = urlsplit(PUBLIC_ORIGIN)
    if (public_url.scheme != ("http" if LOCAL_STAGE else "https")
            or public_url.hostname not in ALLOWED_HOSTS or public_url.username
            or public_url.path or public_url.query or public_url.fragment):
        raise ValueError("Configure PLUGIN_PUBLIC_ORIGIN for account links")
    if LOCAL_STAGE:
        EMAIL_BACKEND = "django.core.mail.backends.filebased.EmailBackend"
        EMAIL_FILE_PATH = os.environ["PLUGIN_STAGE_OUTBOX"]
    else:
        EMAIL_HOST = os.environ["PLUGIN_SMTP_HOST"]
        EMAIL_PORT = int(os.environ.get("PLUGIN_SMTP_PORT", "587"))
        EMAIL_HOST_USER = os.environ["PLUGIN_SMTP_USER"]
        EMAIL_HOST_PASSWORD = os.environ["PLUGIN_SMTP_PASSWORD"]
        DEFAULT_FROM_EMAIL = os.environ["PLUGIN_FROM_EMAIL"]
        EMAIL_USE_TLS = True
        EMAIL_TIMEOUT = 10
