"""A site as small as possible, with everything that differs between sites in the environment."""

import os
from pathlib import Path

DATA_DIR = Path(os.environ["DATA_DIR"])
SITE_NAME = os.environ["SITE_NAME"]
SECRET_KEY = os.environ["SECRET_KEY"]
ALLOWED_HOSTS = [f"{SITE_NAME}.example"]
STRUCTURE = os.environ.get("STRUCTURE", "same")
ROOT_URLCONF = "testsite.urls"
INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.sites"]
SITE_ID = 1
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": DATA_DIR / "db.sqlite3"}}
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": DATA_DIR / "cache"},
    "memory": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
}
USE_TZ = True
