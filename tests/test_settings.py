"""Settings are read once per process, so every environment is tried in a process of its own."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
REQUIRED = {"SITE_URL": "https://a.example.com", "DJANGO_SECRET_KEY": "x"}


def run(code: str, **environment: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup(); from django.conf import settings\n" + code],
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DJANGO_READ_DOT_ENV_FILE": "false",
            **environment,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


def value(code: str, **environment: str):
    result = run(f"import json; print(json.dumps({code}))", **REQUIRED, **environment)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_address_and_secret_are_required():
    assert "SITE_URL" in run("", DJANGO_SECRET_KEY="x").stderr
    assert "DJANGO_SECRET_KEY" in run("", SITE_URL="https://a.example.com").stderr
    assert "without a path" in run("", SITE_URL="https://a.example.com/podcast", DJANGO_SECRET_KEY="x").stderr
    assert "port than 443" in run("", SITE_URL="https://a.example.com:8443", DJANGO_SECRET_KEY="x").stderr


def test_no_other_host_can_set_the_cookies():
    code = "[settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME]"
    assert value(code) == ["__Host-sessionid", "__Host-csrftoken"]
    assert value("settings.MESSAGE_STORAGE").endswith("SessionStorage")
    # Browsers want all three of a __Host- cookie, or they drop it.
    for kind in ("SESSION", "CSRF"):
        code = f"[settings.{kind}_COOKIE_SECURE, settings.{kind}_COOKIE_PATH, settings.{kind}_COOKIE_DOMAIN]"
        assert value(code) == [True, "/", None]
    local = run("print(settings.SESSION_COOKIE_NAME)", SITE_URL="http://localhost:8000", DJANGO_SECRET_KEY="x")
    assert local.stdout.strip() == "sessionid", local.stderr


def test_sqlite_lets_writers_wait(tmp_path):
    code = """(
        [
            __import__("django.db").db.connection.cursor().execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("journal_mode", "synchronous", "journal_size_limit")
        ],
        settings.DATABASES["default"]["CONN_MAX_AGE"],
        settings.DATABASES["default"]["OPTIONS"]["transaction_mode"],
        settings.DATABASES["default"]["ATOMIC_REQUESTS"],
        settings.DATABASES["default"]["NAME"],
    )"""
    assert value(code, DATA_DIR=str(tmp_path)) == [
        ["wal", 2, 64 * 1024 * 1024],  # 2 is FULL
        None,
        "IMMEDIATE",
        False,
        str(tmp_path / "db.sqlite3"),
    ]


def test_login_key():
    code = "len(settings.PDCST_LOGIN_PUBLIC_KEY)"
    assert value(code) == 0
    assert value(code, PDCST_LOGIN_PUBLIC_KEY="A" * 43 + "=") == 32
    for key in ("AAAA", "no base64"):
        assert "PDCST_LOGIN_PUBLIC_KEY must be" in run("", **REQUIRED, PDCST_LOGIN_PUBLIC_KEY=key).stderr


def test_postgres():
    code = '[settings.DATABASES["default"][key] for key in ("ENGINE", "HOST", "NAME", "OPTIONS")]'
    result = value(code, DATABASE_URL="postgres://user:secret@db.example.com/podcast")
    assert result == ["django.db.backends.postgresql", "db.example.com", "podcast", {}]


def test_s3_addresses_are_complete():
    code = '__import__("django.core.files.storage").core.files.storage.default_storage.url("cast_audio/a.mp3")'
    bucket = {
        "MEDIA_STORAGE": "s3",
        "S3_BUCKET_NAME": "podcasts",
        "S3_ACCESS_KEY_ID": "id",
        "S3_SECRET_ACCESS_KEY": "secret",
        "S3_ENDPOINT_URL": "https://s3.example.com",
        "S3_REGION_NAME": "eu-central-1",
        "S3_PREFIX": "customer-a",
    }
    assert value(code, **bucket) == "https://s3.example.com/podcasts/customer-a/cast_audio/a.mp3"
    with_cdn = value(code, **bucket, S3_CUSTOM_DOMAIN="media.example.com")
    assert with_cdn == "https://media.example.com/customer-a/cast_audio/a.mp3"
    # 0 would keep every file that somebody reads in memory.
    assert value(code.replace('url("cast_audio/a.mp3")', "max_memory_size"), **bucket) == 10 * 1024**2


def test_access_to_voxhelm():
    code = "[settings.CAST_VOXHELM_API_BASE, settings.CAST_VOXHELM_MODEL, settings.CAST_VOXHELM_LANGUAGE]"
    # With an address and a key django-cast checks that there is a backend for the tasks. That stopped migrate.
    access = {"CAST_VOXHELM_API_BASE": "https://voxhelm.example.com", "CAST_VOXHELM_API_KEY": "secret"}
    check = "from django.core.management import call_command; call_command('check')"
    assert run(check, **REQUIRED, **access).returncode == 0
    assert value(code, DJANGO_LANGUAGE_CODE="de-at") == ["", "cohere", "de"]
    done = run("", **REQUIRED, **access | {"CAST_VOXHELM_API_KEY": "sec\nret"})
    assert "CAST_VOXHELM_API_KEY may only" in done.stderr and "sec" not in done.stderr.replace("CAST_", "")
    for name in ("TRANSCRIPTS_PER_DAY", "TRANSCRIPT_HOURS_PER_DAY", "TRANSCRIPT_MAX_HOURS"):
        assert "have no 0" in run("", **REQUIRED, **{name: "0"}).stderr


def test_access_to_mediahelm():
    code = "[settings.CAST_RENDITION_TASK_BACKEND, settings.CAST_MEDIAHELM_API_KEY]"
    access = {"CAST_MEDIAHELM_API_BASE": "https://mediahelm.example.com", "CAST_MEDIAHELM_API_KEY": "group.id.secret"}
    check = "from django.core.management import call_command; call_command('check')"
    assert value(code) == ["default", ""]
    assert value(code, **access) == ["cast_conversions", "group.id.secret"]
    assert run(check, **REQUIRED, **access).returncode == 0
    half = run(check, **REQUIRED, **access | {"CAST_MEDIAHELM_API_KEY": ""})
    assert "only work together" in half.stderr
