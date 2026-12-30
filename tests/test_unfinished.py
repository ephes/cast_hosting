"""Uploads wait on the disk of the site, and nothing of them stays when the process is killed."""

import importlib
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from cast.models import Audio
from django.contrib.auth import get_user_model
from django.core.files.move import file_move_safe
from django.core.files.storage import filesystem
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.test import Client
from django.urls import reverse

from hosting import unfinished

# Another process of the same site in the middle of an upload.
UPLOADING = """
import sys, tempfile, time
import django
from django.conf import settings
django.setup()
settings.DATA_DIR = sys.argv[1]
from hosting.unfinished import own_directory
upload = tempfile.NamedTemporaryFile(suffix=".upload", dir=own_directory())
print(upload.name, flush=True)
time.sleep(60)
"""


@pytest.fixture
def place(settings, tmp_path, monkeypatch) -> Path:
    settings.DATA_DIR = tmp_path
    monkeypatch.setattr(tempfile, "tempdir", None)
    return tmp_path / "tmp/unfinished"


@pytest.fixture
def other(tmp_path):
    process = subprocess.Popen([sys.executable, "-c", UPLOADING, tmp_path], stdout=subprocess.PIPE, text=True)
    yield process, Path(process.stdout.readline().strip())
    process.kill()
    process.wait()
    process.stdout.close()


def test_the_web_server_keeps_uploads_on_the_disk_of_the_site(place, monkeypatch):
    monkeypatch.delitem(sys.modules, "config.wsgi", raising=False)
    importlib.import_module("config.wsgi")
    with TemporaryUploadedFile("folge.mp3", "audio/mpeg", 3, None) as upload:
        file = Path(upload.temporary_file_path())
        assert file.is_relative_to(place) and file.parent.stat().st_mode & 0o777 == 0o700


def test_what_a_killed_process_left_goes_with_the_next_start(place, other):
    process, upload = other
    unfinished.keep_on_the_disk()
    assert upload.exists()  # it is still at work, as the old process of a shared parent is for a while
    process.kill()
    process.wait()
    assert upload.exists()
    unfinished.keep_on_the_disk()
    assert not upload.parent.exists() and Path(tempfile.gettempdir()).is_relative_to(place)


def test_something_that_cannot_be_removed_is_no_reason_for_tmp(place):
    place.mkdir(parents=True)
    (place / "a-file").touch()
    unfinished.keep_on_the_disk()
    assert Path(tempfile.gettempdir()).is_relative_to(place)


def test_the_site_starts_with_a_full_disk(place, monkeypatch):
    def full(dir):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tempfile, "mkdtemp", full)
    unfinished.keep_on_the_disk()
    assert tempfile.tempdir is None


def test_a_finished_upload_is_moved_to_the_media(place, settings, tmp_path, silence, setup_instance, monkeypatch):
    settings.MEDIA_ROOT, settings.CAST_PRIVATE_MEDIA_ROOT = str(tmp_path / "media"), str(tmp_path / "private-media")
    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 0
    setup_instance()
    unfinished.keep_on_the_disk()
    moved = []

    def move(old: str, new: str, **options) -> None:
        moved.append(Path(old))
        # On another file system it would have to copy.
        assert Path(old).stat().st_dev == Path(new).parent.stat().st_dev
        file_move_safe(old, new, **options)

    monkeypatch.setattr(filesystem, "file_move_safe", move)
    editor = Client(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    editor.force_login(get_user_model().objects.get())
    upload = SimpleUploadedFile("folge.mp3", silence, content_type="audio/mpeg")
    response = editor.post(reverse("castaudio:add"), {"title": "Folge", "file": upload, "chaptermarks": ""})
    assert response.status_code == 302, response.context["form"].errors
    assert Audio.objects.count() == 1 and moved[0].is_relative_to(place)
    assert not [file for file in place.rglob("*") if file.is_file()]
