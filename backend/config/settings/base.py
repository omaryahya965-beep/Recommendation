"""
Base settings shared by all environments.

Database selection is driven entirely by the DATABASE_URL environment
variable so the same code runs on local Postgres and on Neon.
"""
import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

from .database import database_from_url

BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_dotenv(BASE_DIR / ".env")


def _env_str(*names: str, default: str = "") -> str:
    for name in names:
        raw = os.environ.get(name)
        if raw is None:
            continue
        value = str(raw).strip().strip('"').strip("'")
        if value:
            return value
    return default


SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-insecure-key-change-in-production")

DEBUG = os.environ.get("DEBUG", "False") == "True"

ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    # Makes logout and rotation actually revoke refresh tokens instead of
    # relying on the browser to forget them.
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "corsheaders",
    "drf_spectacular",
]

LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.organizations",
    "apps.audits",
    "apps.workflow",
    "apps.notifications",
    "apps.followup",
    "apps.ai_similarity",
    "apps.ai",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # D12: strict CSP, nosniff, referrer policy and no framing on /api/.
    "apps.core.security.ApiSecurityHeadersMiddleware",
]

ROOT_URLCONF = "config.urls"

# D29: the Django admin's URL prefix. Unchanged locally ("admin/"); set
# DJANGO_ADMIN_PATH in production to move it off the well-known path.
ADMIN_URL_PATH = (os.environ.get("DJANGO_ADMIN_PATH", "admin/").strip().strip("/") or "admin") + "/"
if ADMIN_URL_PATH.startswith("api/"):
    # G5: /api/ responses carry a CSP the admin pages cannot run under.
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured("DJANGO_ADMIN_PATH must not start with api/ (see DEPLOY.md).")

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

# ---------------------------------------------------------------------------
# Database: single DATABASE_URL, identical code for local Postgres and Neon
# ---------------------------------------------------------------------------
DATABASES = {"default": database_from_url(conn_max_age=600)}

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# DRF
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.StandardPagination",
    "PAGE_SIZE": 25,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_RATES": {
        # Credential stuffing guard on login, keyed by client IP.
        "login": os.environ.get("THROTTLE_LOGIN", "10/min"),
        # CSP violation reports (G5), per IP: one bad page can fire many.
        "csp_report": os.environ.get("THROTTLE_CSP_REPORT", "60/min"),
        # Token refresh: its own bucket, also per IP. Many colleagues behind
        # one office NAT refresh around the same time.
        "refresh": os.environ.get("THROTTLE_REFRESH", "120/min"),
        # LLM calls cost money and time.
        "ai": os.environ.get("THROTTLE_AI", "30/min"),
        # Full-table CSV builds.
        "export": os.environ.get("THROTTLE_EXPORT", "12/min"),
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=60),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    # Without this, a rotated refresh token stays valid for its full 7 days.
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    # Reject a token whose user was deactivated, instead of trusting the claim.
    "CHECK_REVOKE_TOKEN": False,
    "USER_AUTHENTICATION_RULE": "apps.accounts.auth_rules.active_user_only",
}

# ---------------------------------------------------------------------------
# Cache — also backs DRF throttling.
# ---------------------------------------------------------------------------
# On Vercel each request may hit a fresh instance, so the default in-memory
# cache gives every instance its own counters and throttling stops being a real
# limit. The database cache uses the Neon connection this project already has,
# which makes the counters shared without adding Redis to the deployment.
CACHE_TABLE = "core_cache"
if os.environ.get("CACHE_BACKEND", "").strip() == "locmem":
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "raqeeb-local",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": CACHE_TABLE,
            "TIMEOUT": 300,
            "OPTIONS": {"MAX_ENTRIES": 10000, "CULL_FREQUENCY": 3},
        }
    }

SPECTACULAR_SETTINGS = {
    "TITLE": "Audit Recommendations Follow-up API",
    "DESCRIPTION": "Tracks implementation of internal audit recommendations in municipalities.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# ---------------------------------------------------------------------------
# i18n / time
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "ar"
TIME_ZONE = os.environ.get("TIME_ZONE", "Asia/Gaza")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static / media
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Whatever settings module is active, `manage.py test` refuses non-local
# databases, forces the local AI provider and blocks outbound network calls.
TEST_RUNNER = "config.test_runner.SafeTestRunner"

# ---------------------------------------------------------------------------
# Uploads: restrict evidence/attachment files by size and type
# ---------------------------------------------------------------------------
MAX_UPLOAD_SIZE_MB = int(os.environ.get("MAX_UPLOAD_SIZE_MB", "20"))
# Cloudinary delivery type for evidence and response attachments. "private"
# means the plain CDN URL does not serve the file; the API hands out signed
# download links that expire (CLOUDINARY_SIGNED_URL_SECONDS).
CLOUDINARY_DELIVERY_TYPE = os.environ.get("CLOUDINARY_DELIVERY_TYPE", "private")
CLOUDINARY_SIGNED_URL_SECONDS = int(os.environ.get("CLOUDINARY_SIGNED_URL_SECONDS", "300"))
ALLOWED_UPLOAD_EXTENSIONS = [
    ".pdf", ".png", ".jpg", ".jpeg", ".doc", ".docx",
    ".xls", ".xlsx", ".csv", ".txt", ".zip",
]

# ---------------------------------------------------------------------------
# AI similarity (existing portable embeddings; consumed by apps.ai)
# ---------------------------------------------------------------------------
# "auto": use sentence-transformers when installed, else hashing n-gram fallback.
SIMILARITY_BACKEND = os.environ.get("SIMILARITY_BACKEND", "auto")
SIMILARITY_THRESHOLD = float(os.environ.get("SIMILARITY_THRESHOLD", "0.85"))

# ---------------------------------------------------------------------------
# AI intelligence layer (decision support only — never workflow authority)
# ---------------------------------------------------------------------------
# Provider: "local" uses deterministic, data-driven heuristics (no API key).
# "openai" uses an OpenAI-compatible Chat Completions API when AI_API_KEY is set.
# If the remote provider fails, services fall back to the local analyzer.
AI_ENABLED = _env_str("AI_ENABLED", default="true").lower() in ("1", "true", "yes")
AI_PROVIDER = _env_str("AI_PROVIDER", default="local").lower()
AI_MODEL = _env_str("AI_MODEL", default="heuristic-v1")
AI_EMBEDDING_MODEL = _env_str("AI_EMBEDDING_MODEL")
# OPENAI_API_KEY is accepted so a Vercel/OpenAI paste still reaches Django.
AI_API_KEY = _env_str("AI_API_KEY", "OPENAI_API_KEY")
AI_BASE_URL = _env_str("AI_BASE_URL", default="https://api.openai.com/v1").rstrip("/")
AI_SIMILARITY_THRESHOLD = float(
    os.environ.get("AI_SIMILARITY_THRESHOLD", os.environ.get("SIMILARITY_THRESHOLD", "0.80"))
)
AI_MAX_CONTEXT_ITEMS = int(os.environ.get("AI_MAX_CONTEXT_ITEMS", "10"))
AI_MAX_OUTPUT_TOKENS = int(os.environ.get("AI_MAX_OUTPUT_TOKENS", "2000"))
AI_TEMPERATURE = float(os.environ.get("AI_TEMPERATURE", "0.2"))
AI_TIMEOUT_SECONDS = int(os.environ.get("AI_TIMEOUT_SECONDS", "30"))
AI_MAX_TOOL_ITERATIONS = int(os.environ.get("AI_MAX_TOOL_ITERATIONS", "6"))
AI_MAX_EXTRACT_CHARS = int(os.environ.get("AI_MAX_EXTRACT_CHARS", "20000"))

CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "CORS_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if origin.strip()
]

# Shared with Vercel Cron (`Authorization: Bearer $CRON_SECRET`). Empty means
# the HTTP endpoint refuses every request; the management command still works.
CRON_SECRET = os.environ.get("CRON_SECRET", "")
