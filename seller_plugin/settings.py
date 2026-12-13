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
    "seller_plugin.workspace_views.limit_multipart",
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
WORKSPACE_DEFAULT_BYTES = int(os.environ.get("PLUGIN_WORKSPACE_DEFAULT_BYTES", "200000000"))
if not 0 <= WORKSPACE_DEFAULT_BYTES <= 2**63 - 1:
    raise ValueError("Workspace quota is outside the supported byte range")
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 2
WB_PERSONAL_OWNER_ID = os.environ.get("PLUGIN_WB_PERSONAL_OWNER_ID", "").strip()
WB_SERVICE_ID = os.environ.get("PLUGIN_WB_SERVICE_ID", "").strip()
WB_SERVICE_SECRET = os.environ.get("PLUGIN_WB_SERVICE_SECRET", "").strip()

STAGE_LINK_ENABLED = LOCAL_STAGE and os.environ.get("PLUGIN_STAGE_LINK_ENABLED") == "1"
if STAGE_LINK_ENABLED:
    STAGE_OIDC_ISSUER = os.environ["PLUGIN_STAGE_OIDC_ISSUER"].rstrip("/")
    STAGE_OIDC_CLIENT_ID = os.environ["PLUGIN_STAGE_OIDC_CLIENT_ID"]
    STAGE_CALC_SERVICE_TOKEN = os.environ["PLUGIN_STAGE_CALC_SERVICE_TOKEN"]
    STAGE_MCP_URL = os.environ.get("PLUGIN_STAGE_MCP_URL", "").strip()
    if STAGE_MCP_URL:
        stage_mcp = urlsplit(STAGE_MCP_URL)
        if (stage_mcp.scheme != "https" or not stage_mcp.hostname or stage_mcp.username is not None
                or stage_mcp.password is not None or stage_mcp.query or stage_mcp.fragment):
            raise ValueError("Configure an HTTPS Stage MCP URL without credentials, query or fragment")
    stage_issuer = urlsplit(STAGE_OIDC_ISSUER)
    if (stage_issuer.scheme != "https" or not stage_issuer.hostname or stage_issuer.username
            or stage_issuer.query or stage_issuer.fragment or len(STAGE_OIDC_ISSUER) > 255):
        raise ValueError("Configure the HTTPS Stage OIDC issuer")
    stage_origin = urlsplit(PUBLIC_ORIGIN)
    if (stage_origin.scheme != "http" or stage_origin.hostname not in ALLOWED_HOSTS
            or stage_origin.username or stage_origin.path or stage_origin.query or stage_origin.fragment):
        raise ValueError("Configure the loopback cabinet origin")
    if not STAGE_CALC_SERVICE_TOKEN.isascii() or len(STAGE_CALC_SERVICE_TOKEN) < 43:
        raise ValueError("Configure a dedicated Stage calculation service token")
CHATGPT_LINK_ENABLED = not LOCAL_STAGE and os.environ.get("PLUGIN_CHATGPT_LINK_ENABLED") == "1"
if CHATGPT_LINK_ENABLED:
    CHATGPT_MCP_URL = os.environ.get("PLUGIN_CHATGPT_MCP_URL", "")
    public_url = urlsplit(PUBLIC_ORIGIN)
    mcp_url = urlsplit(CHATGPT_MCP_URL)
    for raw, parsed, label in (
        (PUBLIC_ORIGIN, public_url, "PLUGIN_PUBLIC_ORIGIN"),
        (CHATGPT_MCP_URL, mcp_url, "PLUGIN_CHATGPT_MCP_URL"),
    ):
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or any(char in raw for char in "?#\\")
                or any(ord(char) <= 32 or ord(char) == 127 for char in raw)):
            raise ValueError(f"Configure an HTTPS URL for {label} without credentials, query or fragment")
        if parsed.port == 0:
            raise ValueError(f"Configure a valid port for {label}")
    if public_url.hostname not in ALLOWED_HOSTS or public_url.path:
        raise ValueError("Configure PLUGIN_PUBLIC_ORIGIN as the HTTPS cabinet origin")

CHATGPT_OAUTH_ENABLED = CHATGPT_LINK_ENABLED and os.environ.get("PLUGIN_CHATGPT_OAUTH_ENABLED") == "1"
if CHATGPT_OAUTH_ENABLED:
    if len(CHATGPT_MCP_URL) > 512:
        raise ValueError("PLUGIN_CHATGPT_MCP_URL exceeds the maximum resource identifier length")
    INSTALLED_APPS.append("oauth2_provider")
    OAUTH2_PROVIDER = {
        "SCOPES": {
            "sellrum": "Sellrum connection check",
            "offline_access": "Renew the Sellrum connection outside the browser session",
        },
        "DEFAULT_SCOPES": ["sellrum"],
        "OAUTH2_VALIDATOR_CLASS": "seller_plugin.direct_oauth.SellrumOAuthValidator",
        "RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR": "seller_plugin.direct_oauth.exact_resource",
        "PKCE_REQUIRED": True,
        "ALLOWED_REDIRECT_URI_SCHEMES": ["https"],
        "ACCESS_TOKEN_EXPIRE_SECONDS": 300,
        "DCR_ENABLED": True,
        "DCR_REGISTRATION_PERMISSION_CLASSES": ("oauth2_provider.dcr.AllowAllDCRPermission",),
        "DCR_REGISTRATION_TOKEN_EXPIRE_SECONDS": 900,
        "OAUTH2_RESPONSE_TYPES_SUPPORTED": ["code"],
        "OAUTH2_GRANT_TYPES_SUPPORTED": ["authorization_code", "refresh_token"],
        "OAUTH2_TOKEN_ENDPOINT_AUTH_METHODS_SUPPORTED": ["none"],
        "OAUTH2_PROTECTED_RESOURCE_IDENTIFIER": CHATGPT_MCP_URL,
        "OAUTH2_PROTECTED_RESOURCE_AUTHORIZATION_SERVERS": [PUBLIC_ORIGIN],
        "OIDC_ISS_ENDPOINT": PUBLIC_ORIGIN,
        "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
        "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
        "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
        "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
        "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
        "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
        "ROTATE_REFRESH_TOKEN": True,
        "REFRESH_TOKEN_REUSE_PROTECTION": True,
    }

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
        "seller_plugin.workspace_admin": {"handlers": ["safe_server"], "level": "INFO", "propagate": False},
        "seller_plugin.direct_mcp": {"handlers": ["safe_server"], "level": "INFO", "propagate": False},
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


# R6 landing candidate, disabled by default and never indexed on loopback.
PUBLIC_SITE_ENABLED = os.environ.get("PLUGIN_PUBLIC_SITE_ENABLED") == "1"
PUBLIC_SITE_INDEXABLE = PUBLIC_SITE_ENABLED and not LOCAL_STAGE and os.environ.get("PLUGIN_PUBLIC_SITE_INDEXABLE") == "1"
if PUBLIC_SITE_ENABLED:
    MIDDLEWARE.insert(0, "seller_plugin.public_site.index_headers")
    site_url = urlsplit(PUBLIC_ORIGIN)
    if (site_url.scheme != ("http" if LOCAL_STAGE else "https")
            or site_url.hostname not in ALLOWED_HOSTS or site_url.username or site_url.password
            or site_url.path or site_url.query or site_url.fragment):
        raise ValueError("Configure a dedicated canonical PUBLIC_ORIGIN for Sellrum site")

# Manager has independent source credentials and a fail-closed enablement boundary.
# No provider is called simply by enabling the public shell.
MANAGER_ENABLED = PUBLIC_SITE_ENABLED and os.environ.get("PLUGIN_MANAGER_ENABLED") == "1"
MANAGER_DATA_ALLOWED = MANAGER_ENABLED and os.environ.get("PLUGIN_MANAGER_DATA_ALLOWED") == "1"
MANAGER_TEST_TRAFFIC = LOCAL_STAGE
MANAGER_CLI_ALLOWED = MANAGER_DATA_ALLOWED and os.environ.get("PLUGIN_MANAGER_CLI_ALLOWED") == "1"
MANAGER_API_ALLOWED = MANAGER_DATA_ALLOWED and os.environ.get("PLUGIN_MANAGER_API_ALLOWED") == "1"
MANAGER_CODEX_SOCKET = os.environ.get("PLUGIN_MANAGER_CODEX_SOCKET", "/run/sellrum-manager-codex/provider.sock")
