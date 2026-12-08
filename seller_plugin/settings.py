"""Settings for the Plugin cabinet."""

import os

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
