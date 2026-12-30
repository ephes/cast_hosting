"""hosting.shared: a site out of a process that was warmed up as another one. The package tests the parent itself."""

import json
import os
import shutil
import subprocess
import sys

import pytest

TEMPLATE = {"SITE_URL": "https://template.example", "DJANGO_SECRET_KEY": "key-of-the-template"}
SITE = {"SITE_URL": "https://site.example", "DJANGO_SECRET_KEY": "key-of-the-site"}

PROCESS = """
import gc, io, json, sys, tempfile
from urllib.parse import urlsplit
from wsgiref.handlers import BaseHandler
from sharedparent import django_site

handler = django_site.load("hosting.shared")
template = django_site.read_settings()
django_site.become(json.loads(sys.argv[1]), "hosting.shared", template)

from django.test import Client
from django.conf import settings
from django.core.files.storage import default_storage
from django.core.mail import EmailMessage
from django.core.management import call_command
from wagtail.users.views import groups

call_command("setup_instance", title="Mine", username="editor", stdout=io.StringIO())  # writes the address
client = Client(headers={"host": "site.example"})
client.handler._middleware_chain = handler._middleware_chain
answers = {path: client.get(path, secure=True) for path in ("/show/", "/show/feed/podcast/mp3/rss.xml", "/cms/login/")}
# Known and harmless: the standard library keeps a copy of the environment and the last addresses it took apart.
BaseHandler.os_environ.clear()
urlsplit.cache_clear()
gc.collect()


def texts(thing):
    # directly, or through a tuple that Python does not track
    for part in gc.get_referents(thing):
        if isinstance(part, str):
            yield part
        elif not gc.is_tracked(part):
            yield from texts(part)


wanted = [name[::-1] for name in ("elpmaxe.etalpmet", "etalpmet-eht-fo-yek")]
holders = {
    f"{type(thing).__module__}.{type(thing).__qualname__}"
    for thing in gc.get_objects()
    if thing is not wanted and any(name in text for text in texts(thing) for name in wanted)
}
print(json.dumps({
    "status": [answer.status_code for answer in answers.values()],
    "feed": answers["/show/feed/podcast/mp3/rss.xml"].content.decode(),
    "login": answers["/cms/login/"].content.decode(),
    "sender": EmailMessage().from_email,
    "mail": [settings.EMAIL_HOST, settings.EMAIL_HOST_PASSWORD, settings.WAGTAIL_PASSWORD_RESET_ENABLED],
    "s3": getattr(default_storage, "access_key", None),
    "holders": sorted(holders),
    # One of the registers in hosting.threads, which no page of the warm-up needs.
    "registers": groups._permission_panel_classes is not None,
    "temporary": tempfile.gettempdir().startswith(f"{settings.DATA_DIR}/tmp/unfinished/"),
}))
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    base = {
        "PATH": os.environ["PATH"],
        "DATA_DIR": str(data),
        "DJANGO_READ_DOT_ENV_FILE": "false",
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_DEBUG": "true",  # static files without collectstatic
        "PYTHONPATH": ".",
    }
    env = {**base, **TEMPLATE}
    setup = ["setup_instance", "--title=Mine", "--username=editor"]
    for command in (["migrate", "--noinput"], setup):
        subprocess.run([sys.executable, "manage.py", *command], env=env, check=True, capture_output=True)

    def run(
        template: dict[str, str] | None = None, before: str = "", **values: str
    ) -> subprocess.CompletedProcess[str]:
        # The warm-up writes into the template, so each run gets a copy of its own, as the parent makes one.
        copy = {"DATA_DIR": str(shutil.copytree(data, tmp_path_factory.mktemp("copy"), dirs_exist_ok=True))}
        site = json.dumps({**base, **SITE, **copy, **values})
        if before:
            subprocess.run([sys.executable, "-c", before], env=env | copy, check=True, capture_output=True)
        return subprocess.run(
            [sys.executable, "-c", PROCESS, site], env=env | copy | (template or {}), capture_output=True, text=True
        )

    return run


def test_the_template_can_be_a_site_with_a_blog(run):
    setup = "import django; django.setup(); from tests.full_site import fill_with_a_blog; fill_with_a_blog()"
    done = run(before=setup)
    assert done.returncode == 0, done.stderr


def test_site_has_its_own_values_and_nothing_of_the_template(run):
    done = run(DJANGO_LANGUAGE_CODE="de")
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)
    assert found["status"] == [200, 200, 200]
    assert "https://site.example/" in found["feed"] and "template.example" not in found["feed"]
    assert "Anmelden" in found["login"]
    assert found["sender"] == "noreply@site.example"
    assert found["registers"]
    assert found["temporary"]
    assert found["holders"] == []


MAIL = {"EMAIL_URL": "smtp+tls://user:password@mail.example:587"}


@pytest.mark.parametrize(
    ("template", "site", "mail"),
    [({}, MAIL, ["mail.example", "password", True]), (MAIL, {}, [None, None, False])],
)
def test_site_has_its_own_mail_server(run, template, site, mail):
    done = run(template, **site)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["mail"] == mail


def test_site_has_its_own_keys_for_s3(run):
    s3 = {"MEDIA_STORAGE": "s3", "S3_BUCKET_NAME": "bucket", "S3_SECRET_ACCESS_KEY": "secret"}
    done = run(s3 | {"S3_ACCESS_KEY_ID": "key-of-the-template"}, **s3, S3_ACCESS_KEY_ID="key-of-the-site")
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)
    assert found["s3"] == "key-of-the-site"
    assert found["holders"] == []


@pytest.mark.parametrize(
    ("values", "setting"),
    [
        ({"GUESTCACHE": "false"}, "GUESTCACHE"),
        (
            {"MEDIA_STORAGE": "s3", "S3_BUCKET_NAME": "b", "S3_ACCESS_KEY_ID": "k", "S3_SECRET_ACCESS_KEY": "s"},
            "MEDIA_STORAGE",
        ),
        ({"DATABASE_URL": "postgres://user@host/name"}, "DATABASES"),
        ({"SITE_URL": "http://site.example"}, "SECURE_PROXY_SSL_HEADER"),
    ],
)
def test_other_differences_are_refused(run, values, setting):
    done = run(**values)
    assert done.returncode == 1
    assert setting in done.stderr and "must be the same" in done.stderr


def test_a_site_may_have_transcripts_when_the_template_has_none(run):
    done = run(CAST_VOXHELM_API_BASE="https://voxhelm.example", CAST_VOXHELM_API_KEY="secret", TRANSCRIPTS_PER_DAY="2")
    assert done.returncode == 0, done.stderr


def test_a_site_may_have_mediahelm_when_the_template_has_none(run):
    done = run(CAST_MEDIAHELM_API_BASE="https://mediahelm.example", CAST_MEDIAHELM_API_KEY="secret")
    assert done.returncode == 0, done.stderr
