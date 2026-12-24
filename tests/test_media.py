from pathlib import Path

import pytest
from django.test import RequestFactory

from hosting.storage import LocalMediaStorage, feed_media_middleware
from hosting.views import media, serve_file


@pytest.fixture
def get(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    Path(tmp_path, "a.mp3").write_bytes(b"0123456789")

    def get(**headers):
        return serve_file(RequestFactory().get("/media/a.mp3", headers=headers), "a.mp3")

    return get


def body(response) -> bytes:
    return b"".join(response.streaming_content)


def test_whole_file(get):
    response = get()
    assert (response.status_code, body(response)) == (200, b"0123456789")
    assert response["Accept-Ranges"] == "bytes"
    assert response["Content-Type"] == "audio/mpeg"


@pytest.mark.parametrize(
    ("wanted", "content", "content_range"),
    [
        ("bytes=0-1", b"01", "bytes 0-1/10"),
        ("bytes=7-", b"789", "bytes 7-9/10"),
        ("bytes=7-99", b"789", "bytes 7-9/10"),
        ("bytes=-2", b"89", "bytes 8-9/10"),
        ("bytes=-99", b"0123456789", "bytes 0-9/10"),
    ],
)
def test_part(get, wanted, content, content_range):
    response = get(Range=wanted)
    assert (response.status_code, body(response)) == (206, content)
    assert response["Content-Range"] == content_range
    assert response["Content-Length"] == str(len(content))


@pytest.mark.parametrize("wanted", ["bytes=10-", "bytes=-0"])
def test_part_outside_the_file(get, wanted):
    response = get(Range=wanted)
    assert (response.status_code, response["Content-Range"]) == (416, "bytes */10")


@pytest.mark.parametrize("wanted", ["bytes=-", "bytes=5-2", "bytes=0-1,4-5", "lines=1-2"])
def test_other_ranges_get_the_whole_file(get, wanted):
    response = get(Range=wanted)
    assert (response.status_code, body(response)) == (200, b"0123456789")


def test_part_of_a_replaced_file_is_not_mixed_with_the_old_one(get):
    unchanged = get()["Last-Modified"]
    assert get(Range="bytes=5-", **{"If-Range": unchanged}).status_code == 206
    assert get(Range="bytes=5-", **{"If-Range": "Thu, 01 Jan 2026 00:00:00 GMT"}).status_code == 200


@pytest.mark.parametrize(
    "path", ["documents/a.pdf", "x/../documents/a.pdf", "/documents/a.pdf", "../media/documents/a.pdf"]
)
def test_documents_are_left_to_wagtail(db, settings, tmp_path, path):
    settings.MEDIA_ROOT = tmp_path / "media"
    Path(settings.MEDIA_ROOT, "documents").mkdir(parents=True)
    Path(settings.MEDIA_ROOT, "documents", "a.pdf").write_bytes(b"private")
    assert media(RequestFactory().get("/media/"), path).status_code == 404


def test_health(client, db):
    response = client.get("/health/", headers={"host": "podcast.example.com"})
    assert (response.status_code, response.content) == (200, b"ok")


@pytest.mark.parametrize(
    ("address", "host"),
    [
        ("/show/feed/podcast/mp3/rss.xml", "https://podcast.example.com"),
        ("/show/feed/atom.xml", "https://podcast.example.com"),
        ("/show/feed/", ""),
        ("/show/folge-1/", ""),
    ],
)
def test_only_feeds_get_complete_media_addresses(address, host):
    def view(request):
        return LocalMediaStorage().url("a.mp3")

    assert feed_media_middleware(view)(RequestFactory().get(address)) == f"{host}/media/a.mp3"
    assert LocalMediaStorage().url("a.mp3") == "/media/a.mp3"
