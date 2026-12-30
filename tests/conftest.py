import io
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command
from PIL import Image
from podcast_feed_reader import parse_feed

from .old_host import NEW_FEED, OLD_FEED, Internet, item, rss

PASSWORD = "only-for-this-test-run"


@pytest.fixture(autouse=True)
def upload_locks(settings, tmp_path):
    """The lock file of an upload stays, and another test would find it in the directory that all of them share."""
    settings.CAST_MEDIA_UPLOAD_LOCK_DIR = str(tmp_path / "upload-locks")


@pytest.fixture
def setup_instance(db, monkeypatch):
    """Run the command as a deploy does and return its output."""
    cache.clear()  # the feed of the test before

    def run(password: str | None = PASSWORD, **options) -> str:
        out = StringIO()
        if password is not None:
            monkeypatch.setattr("sys.stdin", StringIO(password + "\n"))
        call_command(
            "setup_instance",
            **{"title": "Testfunk", "username": "redaktion", "password_stdin": password is not None, **options},
            stdout=out,
        )
        return out.getvalue()

    return run


@pytest.fixture
def silence() -> bytes:
    """One second of silence: 40 MP3 frames of 128 kbit/s and 44.1 kHz without content."""
    return (b"\xff\xfb\x90\x00" + bytes(413)) * 40


@pytest.fixture
def internet(monkeypatch, settings, tmp_path, silence):
    settings.DATA_DIR = tmp_path
    settings.MEDIA_ROOT = tmp_path / "media"
    monkeypatch.setattr("hosting.feed_import.MIN_FREE_BYTES", 0)
    internet = Internet()
    monkeypatch.setattr("hosting.feed_import.read_feed", internet.read_feed)
    monkeypatch.setattr("hosting.feed_import.download", internet.download)
    monkeypatch.setattr("hosting.feed_extras.download", internet.download)
    monkeypatch.setattr("hosting.feed_extras.read_chapters", internet.read_chapters)
    cover = io.BytesIO()
    Image.new("RGB", (30, 30), "red").save(cover, "PNG")
    internet["https://old.example.com/cover"] = cover.getvalue()
    for number in range(1, 10):
        internet[f"https://old.example.com/{number}.mp3"] = silence
    internet[OLD_FEED] = rss(item(3), item(2), item(1))
    return internet


@pytest.fixture
def run(setup_instance, internet):
    setup_instance()

    def run(**options) -> str:
        out = io.StringIO()
        call_command("import_feed", OLD_FEED, **options, stdout=out)
        return out.getvalue()

    return run


@pytest.fixture
def new_feed(client):
    def new_feed():
        client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
        response = client.get(NEW_FEED)
        assert response.status_code == 200
        return parse_feed(response.content, "https://podcast.example.com" + NEW_FEED)

    return new_feed
