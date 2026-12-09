"""
Django settings for Sika Ledger.

Every value that differs between environments (your laptop, CI, a server) is read
from an environment variable, following the "Twelve-Factor App" practice.
Nothing secret is written in this file; see docs/notes/bit-01-setup.md.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# For local development only: copy values from .env into the environment.
# Variables that are already set (for example in CI) take priority.
load_dotenv(BASE_DIR / ".env")


def env(name: str, default: str | None = None) -> str:
    """Read a required environment variable, falling back to a default if one is given."""
    value = os.environ.get(name, default)
    if value is None:
        raise ImproperlyConfigured(f"Environment variable {name} is required")
    return value


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, str(default)).lower() in {"1", "true", "yes"}


# --- Security -------------------------------------------------------------

DEBUG = env_bool("DJANGO_DEBUG", default=False)

# A development key is allowed only when DEBUG is on, so a misconfigured
# production server fails loudly instead of running with a known key.
SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-only-insecure-key" if DEBUG else None)

# Keys for encrypting secrets stored in the database (Bit 12). Comma-separated:
# the FIRST encrypts, ALL can decrypt, so a new key can be added in front and
# old data re-encrypted (manage.py rotate_encryption_keys) before the old key
# is removed. Like SECRET_KEY, required in production.
FIELD_ENCRYPTION_KEYS = [
    k.strip()
    for k in env(
        "FIELD_ENCRYPTION_KEYS",
        "yuxLTKp3QC2O-R29KauPz_oH1JvAFeQT0o8ugifw1ZI=" if DEBUG else None,  # dev only
    ).split(",")
    if k.strip()
]
if not FIELD_ENCRYPTION_KEYS:
    raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS is set but contains no keys")

ALLOWED_HOSTS = [h for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]


# --- Transport security (Bit 12) ------------------------------------------------
# In production every request must arrive over HTTPS. These settings are
# exactly what `manage.py check --deploy` asks for.
if not DEBUG:
    # Plain http requests are redirected to https...
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    # ...except the two paths that health checkers and Prometheus call over plain
    # http inside the private network (Bit 13). Neither carries customer data.
    SECURE_REDIRECT_EXEMPT = [r"^health/$", r"^metrics$"]
    # ...and browsers are told to never use http for this site again (HSTS), for a year.
    SECURE_HSTS_SECONDS = int(env("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    # Preloading hard-codes "https only" into browsers and takes months to undo,
    # so it's a deliberate opt-in by the domain's owner, not a default.
    SECURE_HSTS_PRELOAD = env_bool("DJANGO_HSTS_PRELOAD", False)
    if not SECURE_HSTS_PRELOAD:
        SILENCED_SYSTEM_CHECKS = ["security.W021"]
    # Admin login cookies are never sent over plain http.
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # Behind a load balancer that terminates TLS, Django sees plain http. Trust the
    # proxy's X-Forwarded-Proto header ONLY if the proxy is configured to set it.
    if env_bool("DJANGO_BEHIND_TLS_PROXY", False):
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")


# --- Applications ---------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "ledger",
    "transfers",
    "providers",
    "messaging",
    "notifications",
    "reconciliation",
    "webhooks",
    "security",
    "observability",
    "customers",
    "operations",
    "api",
]

REST_FRAMEWORK = {
    # Every endpoint requires an API key unless a view explicitly says otherwise (NFR-6).
    "DEFAULT_AUTHENTICATION_CLASSES": ["api.authentication.ApiKeyAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "api.errors.exception_handler",
    "DEFAULT_THROTTLE_CLASSES": ["security.ratelimit.ApiClientRateThrottle"],
    "UNAUTHENTICATED_USER": None,
}

MIDDLEWARE = [
    # First, so it times and logs everything, including what later middleware rejects.
    "observability.middleware.ObservabilityMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Serves the admin's CSS/JS from the app itself: no separate web server needed.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# --- Database -------------------------------------------------------------
# PostgreSQL only. SQLite is not used even in tests, because the ledger
# depends on PostgreSQL's locking and constraint behaviour.

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "sika"),
        "USER": env("POSTGRES_USER", "sika"),
        "PASSWORD": env("POSTGRES_PASSWORD", "sika-dev-password" if DEBUG else None),
        "HOST": env("POSTGRES_HOST", "localhost"),
        "PORT": env("POSTGRES_PORT", "5433"),
        # Reuse connections for up to 60 s instead of opening one per request.
        "CONN_MAX_AGE": 60,
    }
}


# --- Internationalisation -------------------------------------------------

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Accra"
USE_I18N = True
USE_TZ = True  # store all timestamps in UTC; convert only for display


# --- Static files and defaults --------------------------------------------

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"  # filled by `collectstatic` when the image is built
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# --- Messaging (Bit 8) ----------------------------------------------------------
# Redpanda / Kafka. Port 19092 is the "external" listener in compose.yaml.
KAFKA_BOOTSTRAP_SERVERS = env("KAFKA_BOOTSTRAP_SERVERS", "localhost:19092")
TRANSFER_EVENTS_TOPIC = env("TRANSFER_EVENTS_TOPIC", "transfer-events")
# Prepended to consumer group names, so environments sharing one broker stay apart.
KAFKA_GROUP_PREFIX = env("KAFKA_GROUP_PREFIX", "")

# --- Providers (Bit 9) -----------------------------------------------------------
# Other wallet operators and banks we can pay out to. Locally these are the
# simulators: python -m provider_sim.server --name volta-wallet --port 9001
PROVIDERS = {
    "volta-wallet": {
        "base_url": env("PROVIDER_VOLTA_WALLET_URL", "http://127.0.0.1:9001"),
        "currency": "GHS",
    },
}
PAYOUT_CLIENT_OPTIONS = {"timeout": 2.0, "max_attempts": 3, "backoff_base": 0.2}

# --- Webhooks (Bit 11) -------------------------------------------------------------
# Clients choose the URLs we call, so by default we refuse plain http and any
# private, loopback or link-local address (SSRF protection). Development
# relaxes this so a receiver on localhost works.
WEBHOOK_ALLOW_HTTP = env_bool("WEBHOOK_ALLOW_HTTP", DEBUG)
WEBHOOK_ALLOW_PRIVATE_HOSTS = env_bool("WEBHOOK_ALLOW_PRIVATE_HOSTS", DEBUG)
WEBHOOK_TIMEOUT = 5.0

# --- Rate limits (Bit 12): (requests, window in seconds), per API client ------------
RATE_LIMITS = {
    "transfer_create": (int(env("RATE_LIMIT_TRANSFERS_PER_MINUTE", "60")), 60),
    "default": (int(env("RATE_LIMIT_REQUESTS_PER_MINUTE", "600")), 60),
}

# Velocity rules (FR-11, Bit 14): per customer wallet, checked when money is reserved.
VELOCITY_LIMITS = {
    "daily_amount": int(env("VELOCITY_DAILY_PESEWAS", "2000000")),  # GHS 20,000 per 24 hours
    "hourly_count": int(env("VELOCITY_HOURLY_TRANSFERS", "30")),  # transfers per hour
}

# --- Customer web app (Bit 15) ----------------------------------------------------
LOGIN_URL = "customers:sign_in"
LOGIN_REDIRECT_URL = "customers:home"
# Signed out after 15 minutes without activity: a lost or shared phone shouldn't stay
# signed in to a wallet. Every request resets the clock.
SESSION_COOKIE_AGE = 15 * 60
SESSION_SAVE_EVERY_REQUEST = True
# Failed sign-ins allowed per phone, per IP address, within a window of seconds.
SIGN_IN_FAILURE_LIMITS = (5, 20, 15 * 60)
# Customers have passwords now, so they must be decent ones. (Missing until Bit 15:
# nothing used passwords before, and a test caught "1234" being accepted.)
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Observability (Bit 13) ---------------------------------------------------------
# LOG_FORMAT=json in containers (one JSON object per line); readable text in development.
LOG_FORMAT = env("LOG_FORMAT", "text")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "observability.logs.RequestIdFilter"}},
    "formatters": {
        "json": {"()": "observability.logs.JsonFormatter"},
        "text": {"format": "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": LOG_FORMAT,
            "filters": ["request_id"],
        }
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        # Our middleware logs every request; Django's own request log would duplicate it.
        "django.server": {"level": "WARNING"},
        # Django logs each 4xx again AFTER our middleware finishes, so without a request id.
        # Our request line already has the status; keep Django's logger for 5xx errors.
        "django.request": {"level": "ERROR"},
    },
}
# Prometheus must send this as a bearer token to read /metrics. Empty = open (development).
METRICS_TOKEN = env("METRICS_TOKEN", "")
