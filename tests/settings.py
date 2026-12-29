"""The settings of an instance as a deploy would configure them, with data in a temporary directory."""

import atexit
import os
import shutil
import tempfile

_data_dir = tempfile.mkdtemp(prefix="cast-hosting-tests-")
atexit.register(shutil.rmtree, _data_dir, ignore_errors=True)

# DATABASE_URL may choose a PostgreSQL server for the test database.
for _name in ("ACCOUNT_URL", "DJANGO_CACHE_LOCATION", "DJANGO_DEBUG", "EMAIL_URL", "MEDIA_STORAGE"):
    os.environ.pop(_name, None)
os.environ.update(
    {
        "DJANGO_READ_DOT_ENV_FILE": "false",
        "DJANGO_SECRET_KEY": "test-only",
        "SITE_URL": "https://podcast.example.com",
        "DATA_DIR": _data_dir,
        "DJANGO_LANGUAGE_CODE": "de",
        # Most tests never commit, and the cache for guests rightly does not see their changes.
        "GUESTCACHE": "false",
    }
)

from config.settings import *  # noqa: E402, F403

# The tests need no collectstatic and no slow password hashes.
STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}  # noqa: F405
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
