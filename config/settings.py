"""Settings of one podcast site. Everything that differs between instances comes from the environment.

The variables are described in docs/deployment.md.
"""

import base64
import re
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

import environ
from cast import CAST_APPS, CAST_MIDDLEWARE
from django.core.exceptions import ImproperlyConfigured
from guestcache.presets import DJANGO_CAST

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env()
if env.bool("DJANGO_READ_DOT_ENV_FILE", default=True):
    # Variables of the process win over the file.
    env.read_env(BASE_DIR / ".env")

DEBUG = env.bool("DJANGO_DEBUG", default=False)
SECRET_KEY = env("DJANGO_SECRET_KEY")

# ADDRESS
# ----------------------------------------------------------------------------
# Public origin of the site, for example https://my-podcast.example.com.
SITE_URL = env("SITE_URL").rstrip("/")
_site = urlsplit(SITE_URL)
if _site.scheme not in {"http", "https"} or not _site.hostname or f"{_site.scheme}://{_site.netloc}" != SITE_URL:
    raise ImproperlyConfigured("SITE_URL must be an origin such as https://my-podcast.example.com, without a path.")
if _site.scheme == "https" and _site.port not in {None, 443}:
    raise ImproperlyConfigured("SITE_URL cannot use https on another port than 443: Wagtail would write http links.")

# DJANGO_ALLOWED_HOSTS only adds names, for example localhost for a health check.
ALLOWED_HOSTS = [_site.hostname, *env.list("DJANGO_ALLOWED_HOSTS", default=[])]
CSRF_TRUSTED_ORIGINS = [SITE_URL]
WAGTAILADMIN_BASE_URL = SITE_URL

# The reverse proxy ends TLS, redirects http to https and sends HSTS. It has to
# set X-Forwarded-Proto itself, and the app must only be reachable through it.
if _site.scheme == "https":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # Another site below the same domain can set cookies for the whole domain, and the browser
    # sends them here too. It accepts a __Host- name only from this very host.
    SESSION_COOKIE_NAME = "__Host-sessionid"
    CSRF_COOKIE_NAME = "__Host-csrftoken"
    GUEST_COOKIE_NAME = "__Host-guest"
else:
    GUEST_COOKIE_NAME = "guest"

# LOGIN FROM THE MANAGEMENT SITE
# ----------------------------------------------------------------------------
# Public Ed25519 key of the site that may sign customers in; empty turns it off.
try:
    PDCST_LOGIN_PUBLIC_KEY = base64.b64decode(env("PDCST_LOGIN_PUBLIC_KEY", default=""), validate=True)
except ValueError:
    PDCST_LOGIN_PUBLIC_KEY = b"invalid"
if len(PDCST_LOGIN_PUBLIC_KEY) not in {0, 32}:
    raise ImproperlyConfigured("PDCST_LOGIN_PUBLIC_KEY must be 32 bytes in base64.")

# Which site this is, as that one knows it. Names can go to somebody else, and a restore can bring an older site back.
# With an id only links for this very site work.
PDCST_SITE_ID = env("PDCST_SITE_ID", default="")

# Address of the customer's account on that site. The start page of the CMS leads back to it.
ACCOUNT_URL = env("ACCOUNT_URL", default="")

# APPS
# ----------------------------------------------------------------------------
INSTALLED_APPS = [
    "hosting",
    "guestcache",  # also when it is switched off, see GUESTCACHE
    "django_tasks_db",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.postgres",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "crispy_bootstrap5",
    "cast_bootstrap5.apps.CastBootstrap5Config",
    "cast_vue.apps.CastVueConfig",
    "cast_react.apps.CastReactConfig",
    "cast_svelte.apps.CastSvelteConfig",
    "cast_webcomponents.apps.CastWebcomponentsConfig",
    *CAST_APPS,
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Before everything that knows a page of the site, first of all the cache. In front of it are only static files.
    "hosting.private_site.door",
    # Before everything that looks at the visitor.
    "guestcache.middleware.GuestCache",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "guestcache.csrf.GuestCsrf",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "hosting.addresses.old_addresses_middleware",  # after the redirects of Wagtail, which come from the inside
    *CAST_MIDDLEWARE,
    "hosting.storage.feed_media_middleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
SITE_ID = 1
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "OPTIONS": {
            "loaders": [("django.template.loaders.cached.Loader", ["hosting.themes.Loader"])],
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "cast.context_processors.site_template_base_dir",
                "guestcache.csrf.no_token",
                "hosting.footer.context_processor",
            ],
        },
    },
]

# Not in a cookie, which would have a name that other sites below the domain can use.
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# LANGUAGE
# ----------------------------------------------------------------------------
# Language of the pages, the CMS and the feed.
LANGUAGE_CODE = env("DJANGO_LANGUAGE_CODE", default="en")
TIME_ZONE = env("DJANGO_TIME_ZONE", default="UTC")
USE_I18N = True
USE_TZ = True

# DATA OF THE INSTANCE
# ----------------------------------------------------------------------------
# Instances may share the code, never this directory.
DATA_DIR = Path(env("DATA_DIR", default=str(BASE_DIR / "data")))

DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{DATA_DIR / 'db.sqlite3'}")}
DATABASES["default"]["CONN_MAX_AGE"] = 60
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    # Without IMMEDIATE a transaction that reads before it writes fails at once
    # with "database is locked" while another one writes, and visitors lose
    # their comments. For the same reason ATOMIC_REQUESTS stays off: every page
    # view would take the only write lock.
    DATABASES["default"]["OPTIONS"] = {
        "transaction_mode": "IMMEDIATE",
        "timeout": 20,
        # FULL, not NORMAL: a power cut would take the last seconds of
        # confirmed comments. The limit shrinks the WAL file again after a
        # long read has let it grow.
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA journal_size_limit=67108864;",
    }
    # Opening costs a millisecond per request, and closing the last connection
    # removes the WAL file. Safe with a fixed number of WSGI processes or threads.
    DATABASES["default"]["CONN_MAX_AGE"] = None

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": env("DJANGO_CACHE_LOCATION", default=str(DATA_DIR / "cache")),
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
}
# PAGES FOR GUESTS FROM MEMORY
# ----------------------------------------------------------------------------
# Off, the site works as without the package. The app stays installed: it takes its triggers
# out of the way when a migration rebuilds a table of SQLite.
GUESTCACHE = {
    **DJANGO_CAST,
    "ENABLED": env.bool("GUESTCACHE", default=True),
    "MAX_BYTES": 16 * 1024 * 1024,
    "VIEWS": DJANGO_CAST["VIEWS"] | {"home"},
    # Of a site that was private once. As long as it is, nothing comes out of the cache or gets into it.
    "IGNORED_COOKIES": {GUEST_COOKIE_NAME},
}
if GUESTCACHE["ENABLED"]:
    # django-cast's own feed cache of five minutes would hand on outdated feeds.
    CACHES["feeds"] = {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}
    CACHE_MIDDLEWARE_ALIAS = "feeds"

# The file cache cannot release the reservation of a finished upload; file locks can.
CAST_MEDIA_UPLOAD_LOCK_DIR = str(DATA_DIR / "upload-locks")

# MEDIA AND STATIC FILES
# ----------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = env("DJANGO_STATIC_ROOT", default=str(BASE_DIR / "staticfiles"))

MEDIA_URL = "/media/"
MEDIA_ROOT = str(DATA_DIR / "media")
CAST_PRIVATE_MEDIA_ROOT = str(DATA_DIR / "private-media")

STORAGES = {
    "default": {"BACKEND": "hosting.storage.LocalMediaStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG
        else "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}

MEDIA_STORAGE = env("MEDIA_STORAGE", default="local")
if MEDIA_STORAGE == "s3":
    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": env("S3_BUCKET_NAME"),
            "access_key": env("S3_ACCESS_KEY_ID"),
            "secret_key": env("S3_SECRET_ACCESS_KEY"),
            "endpoint_url": env("S3_ENDPOINT_URL", default="") or None,
            "region_name": env("S3_REGION_NAME", default="") or None,
            # Public host of the files, for example a CDN. Default: the address of the bucket.
            "custom_domain": env("S3_CUSTOM_DOMAIN", default="") or None,
            # Folder of this instance in a shared bucket.
            "location": env("S3_PREFIX", default=""),
            "signature_version": "s3v4",
            "querystring_auth": False,
            "file_overwrite": False,
            # Reading a longer file goes over a temporary one. Without a limit all of it would be in memory.
            "max_memory_size": 10 * 1024**2,
            "object_parameters": {"CacheControl": "max-age=604800"},
        },
    }
elif MEDIA_STORAGE != "local":
    raise ImproperlyConfigured("MEDIA_STORAGE must be local or s3.")

# MAIL
# ----------------------------------------------------------------------------
# Without EMAIL_URL no mail is sent.
globals().update(env.email_url("EMAIL_URL", default="dummymail://"))
# Then the login page must not offer a link by mail that never comes.
WAGTAIL_PASSWORD_RESET_ENABLED = bool(env("EMAIL_URL", default=""))
DEFAULT_FROM_EMAIL = SERVER_EMAIL = env("DJANGO_DEFAULT_FROM_EMAIL", default=f"noreply@{_site.hostname}")

# LOGGING
# ----------------------------------------------------------------------------
# Without DEBUG Django only mails errors to ADMINS, which is empty.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {"guestcache": {"level": "INFO"}},
}

# WAGTAIL AND DJANGO-CAST
# ----------------------------------------------------------------------------
WAGTAIL_SITE_NAME = _site.hostname
# Editors cannot update Wagtail, so do not ask its server for new releases.
WAGTAIL_ENABLE_UPDATE_CHECK = False
# django-cast has no addresses with umlauts: one such episode would break the whole feed.
WAGTAIL_ALLOW_UNICODE_SLUGS = False
WAGTAILIMAGES_MAX_UPLOAD_SIZE = 30 * 1024 * 1024

CAST_CUSTOM_THEMES = [
    ("bootstrap5", "Bootstrap 5"),
    ("vue", "Vue"),
    ("react", "React"),
    ("svelte", "Svelte"),
    ("webcomponents", "Web Components"),
]
CRISPY_ALLOWED_TEMPLATE_PACKS = ["bootstrap4", "bootstrap5"]
CRISPY_TEMPLATE_PACK = "bootstrap5"

# django-cast's own player; the alternative loads files from another host.
CAST_AUDIO_PLAYER = "custom"
CAST_AUDIO_PLAYER_COMPACT_ON_PHONES = True
# Whoever submits a feed to the podcast apps gets all episodes, each with the file there is, only the text
# of an episode as its show notes, and "true" or "false" as Apple wants it.
CAST_FEED_ALL_EPISODES = True
CAST_FEED_BODY_ONLY = True
CAST_FEED_EXPLICIT_TRUE_FALSE = True
CAST_AUDIO_UPLOAD_MAX_BYTES = 512 * 1024 * 1024
# One field for a new audio, which knows the format by itself.
CAST_AUDIO_UPLOAD_SINGLE_FILE = True
CSRF_FAILURE_VIEW = "cast.views.defaults.csrf_failure"

# TRANSCRIPTS
# ----------------------------------------------------------------------------
# Without an address and a key of Voxhelm the CMS has no button for it.
CAST_VOXHELM_API_BASE = env("CAST_VOXHELM_API_BASE", default="").strip()
CAST_VOXHELM_API_KEY = env("CAST_VOXHELM_API_KEY", default="").strip()
if not re.fullmatch("[!-~]*", CAST_VOXHELM_API_KEY):
    # http.client would refuse it too, but with an error that names the key.
    raise ImproperlyConfigured("CAST_VOXHELM_API_KEY may only have visible ASCII characters.")
# The access belongs to the host: no page for it in the CMS, and what a site stored earlier does not count.
CAST_VOXHELM_SITE_SETTINGS = False
CAST_VOXHELM_MODEL = env("CAST_VOXHELM_MODEL", default="cohere")
CAST_VOXHELM_LANGUAGE = env("CAST_VOXHELM_LANGUAGE", default=LANGUAGE_CODE.partition("-")[0])
CAST_VOXHELM_DIARIZATION_ENABLED = env.bool("CAST_VOXHELM_DIARIZATION_ENABLED", default=True)
# The jobs of customers come after those of the host.
CAST_VOXHELM_PRIORITY = env("CAST_VOXHELM_PRIORITY", default="low")
# Voxhelm could not load the audio of a draft.
CAST_VOXHELM_UPLOAD_AUDIO = True
CAST_VOXHELM_UPLOAD_MAX_BYTES = CAST_AUDIO_UPLOAD_MAX_BYTES
# Seconds that a job may take, with its time in Voxhelm's queue.
CAST_VOXHELM_POLL_TIMEOUT = env.int("CAST_VOXHELM_POLL_TIMEOUT", default=6 * 60 * 60)
# Fair use: one job at a time, and these limits. What is above the limits of a day waits for the next one.
TRANSCRIPTS_PER_DAY = env.int("TRANSCRIPTS_PER_DAY", default=5)
TRANSCRIPT_HOURS_PER_DAY = env.float("TRANSCRIPT_HOURS_PER_DAY", default=8)
TRANSCRIPT_MAX_HOURS = env.float("TRANSCRIPT_MAX_HOURS", default=4)
if min(TRANSCRIPTS_PER_DAY, TRANSCRIPT_HOURS_PER_DAY, TRANSCRIPT_MAX_HOURS) <= 0:
    raise ImproperlyConfigured(
        "The limits TRANSCRIPTS_PER_DAY, TRANSCRIPT_HOURS_PER_DAY and TRANSCRIPT_MAX_HOURS have no 0."
    )

# PHOTOS AND VIDEOS
# ----------------------------------------------------------------------------
# With an address and a key of Mediahelm, that service makes the sizes of the photos and converts the videos. Without
# them the site scales photos itself, and videos stay as they were uploaded.
CAST_MEDIAHELM_API_BASE = env("CAST_MEDIAHELM_API_BASE", default="").strip()
CAST_MEDIAHELM_API_KEY = env("CAST_MEDIAHELM_API_KEY", default="").strip()

# A click only writes a line into the database; manage.py run_transcripts and run_conversions do the work.
TASKS = {
    "default": {"BACKEND": "django_tasks.backends.immediate.ImmediateBackend"},
    "cast_transcripts": {"BACKEND": "django_tasks_db.DatabaseBackend"},
    "cast_conversions": {"BACKEND": "django_tasks_db.DatabaseBackend"},
}
CAST_RENDITION_TASK_BACKEND = "cast_conversions" if CAST_MEDIAHELM_API_BASE and CAST_MEDIAHELM_API_KEY else "default"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "hosting.program_access.ProgramAuthentication",  # first, because its header makes 401 of a refusal
        "rest_framework.authentication.SessionAuthentication",
    ),
    # The limit of comments per visitor counts by the address that the reverse proxy adds.
    "NUM_PROXIES": 1,
}

COMMENTS_APP = "cast.comments"
if GUESTCACHE["ENABLED"]:
    # The form holds the time when it was rendered: longer than a page stays in memory (four hours).
    COMMENTS_TIMEOUT = 24 * 60 * 60
CAST_COMMENTS_ENABLED = True
CAST_COMMENTS_EXCLUDE_FIELDS = ("email", "url", "title")


def _vite_app(package: str, prefix: str) -> dict[str, object]:
    static = Path(find_spec(package).origin).parent / "static"
    return {"static_url_prefix": prefix, "manifest_path": static / prefix / "manifest.json"}


DJANGO_VITE = {
    "cast": _vite_app("cast", "cast/vite/"),
    "cast-bootstrap5": _vite_app("cast_bootstrap5", "cast_bootstrap5/vite/"),
    "cast_vue": _vite_app("cast_vue", "cast_vue/"),
    "cast_react": _vite_app("cast_react", "cast_react/"),
    "cast_svelte": _vite_app("cast_svelte", "cast_svelte/"),
}
