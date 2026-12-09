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

ALLOWED_HOSTS = [h for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]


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
    "api",
]

REST_FRAMEWORK = {
    # Every endpoint requires an API key unless a view explicitly says otherwise (NFR-6).
    "DEFAULT_AUTHENTICATION_CLASSES": ["api.authentication.ApiKeyAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "api.errors.exception_handler",
    "UNAUTHENTICATED_USER": None,
}

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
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
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# --- Messaging (Bit 8) ----------------------------------------------------------
# Redpanda / Kafka. Port 19092 is the "external" listener in compose.yaml.
KAFKA_BOOTSTRAP_SERVERS = env("KAFKA_BOOTSTRAP_SERVERS", "localhost:19092")
TRANSFER_EVENTS_TOPIC = env("TRANSFER_EVENTS_TOPIC", "transfer-events")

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
