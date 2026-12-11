"""Django settings for Unified Hospital Management System."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    "django-insecure-hms-saas-dev-key-change-in-production",
)

# SaaS Tenant Defaults (overridable via .env and live HospitalSettings UI)
DEFAULT_HOSPITAL_NAME = os.environ.get("HOSPITAL_NAME", "CarePlus Hospital")
DEFAULT_HOSPITAL_SHORT_CODE = os.environ.get("HOSPITAL_SHORT_CODE", "CP")
DEFAULT_HOSPITAL_TAGLINE = os.environ.get("HOSPITAL_TAGLINE", "Dental • Eye • Medical • Opticals")
DEFAULT_UHID_PREFIX = os.environ.get("UHID_PREFIX", "UH")

DEBUG = os.environ.get("DEBUG", "True").lower() in ("true", "1", "yes")

IS_TESTING = any(
    arg in ("test", "pytest") or arg.endswith(("pytest", "pytest.exe"))
    for arg in sys.argv
) or bool(os.environ.get("PYTEST_CURRENT_TEST"))

# Block automated/sandbox test runs from ever hitting the live local WhatsApp Bridge.
WHATSAPP_ALLOW_LIVE_BRIDGE = (
    not IS_TESTING
    and os.environ.get("WHATSAPP_ALLOW_LIVE_BRIDGE", "True").lower() in ("true", "1", "yes")
)

# Offload automatic WhatsApp bridge dispatches to a background worker thread so
# clinical, billing, and OPD HTTP requests return immediately without waiting on WhatsApp Web.
WHATSAPP_ASYNC_DISPATCH = (
    not IS_TESTING
    and os.environ.get("WHATSAPP_ASYNC_DISPATCH", "True").lower() in ("true", "1", "yes")
)

TEST_RUNNER = "hospital.test_runner.SafeHospitalTestRunner"

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django_htmx",
    "core",
    "accounts",
    "patients",
    "appointments",
    "dental",
    "ophthalmology",
    "prescriptions",
    "billing",
    "reports",
    "notifications",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
]

ROOT_URLCONF = "hospital.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.hospital_context",
                "notifications.context_processors.whatsapp_settings",
            ],
        },
    },
]

WSGI_APPLICATION = "hospital.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {
            "timeout": 30,
            "transaction_mode": "IMMEDIATE",
            "init_command": (
                "PRAGMA journal_mode=WAL; "
                "PRAGMA synchronous=NORMAL; "
                "PRAGMA temp_store=MEMORY; "
                "PRAGMA busy_timeout=30000;"
            ),
        },
    }
}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"

SESSION_COOKIE_AGE = 60 * 60 * 10  # 10-hour clinic shift
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
