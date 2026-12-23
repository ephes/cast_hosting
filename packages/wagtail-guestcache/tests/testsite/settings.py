"""A plain Wagtail site. GUESTCACHE_TEST_PG=<socket directory>:<port> runs the tests on PostgreSQL."""

import atexit
import os
import shutil
import tempfile

_dir = tempfile.mkdtemp(prefix="guestcache-tests-")
atexit.register(shutil.rmtree, _dir, ignore_errors=True)

SECRET_KEY = "test-only"
ALLOWED_HOSTS = ["*"]
USE_TZ = True
SITE_ID = 1
ROOT_URLCONF = "testsite.urls"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
MEDIA_ROOT = _dir
WAGTAIL_SITE_NAME = "Test"
WAGTAILADMIN_BASE_URL = "http://testserver"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "testsite",
    "guestcache",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "wagtail.contrib.redirects",
    "wagtail.embeds",
    "wagtail.sites",
    "wagtail.users",
    "wagtail.snippets",
    "wagtail.documents",
    "wagtail.images",
    "wagtail.search",
    "wagtail.admin",
    "wagtail",
    "modelcluster",
    "taggit",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "testsite.middleware.other_host",
    "guestcache.middleware.GuestCache",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "guestcache.csrf.GuestCsrf",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "wagtail.contrib.redirects.middleware.RedirectMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "guestcache.csrf.no_token",
            ],
        },
    },
]
GUESTCACHE = {
    "VIEWS": {"probe", "slow"},
    "PARAMS": {"tag"},
    "HEADERS": {"HTTP_HX_REQUEST": {"true"}, "HTTP_HX_TARGET": {"list"}},
    "PAGE_TABLES": {"testsite_remark": "{row}.page_pk"},
}

if _pg := os.environ.get("GUESTCACHE_TEST_PG"):
    _host, _port = _pg.rsplit(":", 1)
    INSTALLED_APPS.append("django.contrib.postgres")
    DATABASES = {
        "default": {"ENGINE": "django.db.backends.postgresql", "NAME": "postgres", "HOST": _host, "PORT": _port}
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": f"{_dir}/db.sqlite3",
            "OPTIONS": {"transaction_mode": "IMMEDIATE", "init_command": "PRAGMA journal_mode=WAL"},
            "TEST": {"NAME": f"{_dir}/test.sqlite3"},
        }
    }
