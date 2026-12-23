"""Downloads from a local server that plays the internet; 127.0.0.2 plays an internal address."""

import io
import socket
import threading
import time
from collections.abc import Callable
from contextlib import suppress

import pytest

from podcast_feed_reader import FeedError, download, read_feed
from podcast_feed_reader.fetch import _is_public


@pytest.fixture
def serve(monkeypatch):
    """Answer every connection with what ``answer(path)`` yields; return the address of the server."""
    monkeypatch.setattr("podcast_feed_reader.fetch._is_public", lambda address: address == "127.0.0.1")
    listener = socket.create_server(("127.0.0.1", 0))
    paths: list[str] = []

    def start(answer: Callable):
        def run():
            with suppress(OSError):
                while True:
                    connection, _ = listener.accept()
                    with connection, suppress(OSError):
                        path = connection.recv(65536).split()[1].decode()
                        paths.append(path)
                        for part in answer(path):
                            connection.sendall(part)

        threading.Thread(target=run, daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}"

    start.paths = paths
    yield start
    listener.close()


def ok(body: bytes, headers: str = "Content-Type: audio/mpeg\r\n") -> list[bytes]:
    return [f"HTTP/1.1 200 OK\r\n{headers}Content-Length: {len(body)}\r\n\r\n".encode() + body]


def redirect(target: str) -> list[bytes]:
    return [f"HTTP/1.1 302 Found\r\nLocation: {target}\r\nContent-Length: 0\r\n\r\n".encode()]


def fetch(url: str, max_bytes: int = 1000, seconds: float = 5):
    output = io.BytesIO()
    result = download(url, output, max_bytes=max_bytes, seconds=seconds)
    return result, output.getvalue()


def refused(url: str, **limits) -> str:
    with pytest.raises(FeedError) as caught:
        fetch(url, **limits)
    return caught.value.code


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1%en0",
        "fd00::1",
        "fec0::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::127.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "2002:7f00:1::",
    ],
)
def test_internal_addresses(address):
    assert not _is_public(address)


@pytest.mark.parametrize("address", ["1.1.1.1", "2606:4700:4700::1111", "::ffff:1.1.1.1"])
def test_public_addresses(address):
    assert _is_public(address)


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://2130706433/"])
def test_a_feed_at_an_internal_address_is_refused(url):
    with pytest.raises(FeedError) as caught:
        read_feed(url)
    assert caught.value.code == "unsafe_address"


def test_a_name_with_one_internal_address_is_refused(monkeypatch):
    found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80)) for ip in ("1.1.1.1", "10.0.0.1")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: found)
    assert refused("http://example.com/") == "unsafe_address"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com/feed",
        "file:///etc/hosts",
        "ftp://example.com/",
        "http://",
        "http://a:b/",
        "http://a/" + "b" * 5000,
    ],
)
def test_other_addresses_are_refused(url):
    assert refused(url) == "invalid_address"


def test_redirects_are_followed(serve):
    url = serve(lambda path: {"/a?x=1": redirect("/b%20ö"), "/b%20%C3%B6": ok(b"audio")}[path])
    result, content = fetch(url + "/a?x=1")
    assert (result.url, result.content_type, result.size) == (url + "/b%20%C3%B6", "audio/mpeg", 5)
    assert content == b"audio"


@pytest.mark.parametrize(
    ("target", "code"),
    [
        ("http://127.0.0.2/", "unsafe_address"),
        ("//127.0.0.2/", "unsafe_address"),
        ("file:///etc/hosts", "invalid_address"),
        ("http://[", "invalid_address"),
        ("", "unreachable"),
        ("/again", "unreachable"),
    ],
)
def test_redirects_that_are_refused(serve, target, code):
    assert refused(serve(lambda path: redirect(target))) == code
    assert len(serve.paths) == (11 if target == "/again" else 1)


def test_spaces_and_umlauts_in_an_address(serve):
    url = serve(lambda path: ok(path.encode()))
    assert fetch(url + "/Folge 1 ä.mp3?q=ü&x=%20#part")[1] == b"/Folge%201%20%C3%A4.mp3?q=%C3%BC&x=%20"


def test_proxy_settings_are_ignored(serve, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.2:1/")
    assert fetch(serve(lambda path: ok(b"x")))[1] == b"x"


def test_error_of_the_server(serve):
    url = serve(lambda path: [b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"])
    with pytest.raises(FeedError, match=r"^127\.0\.0\.1 answers with the error 404\.$"):
        fetch(url + "/secret-token")


@pytest.mark.parametrize("answer", [ok(b"x" * 11), [b"HTTP/1.1 200 OK\r\n\r\n", b"x" * 11]])
def test_too_large_with_and_without_a_length(serve, answer):
    assert refused(serve(lambda path: answer), max_bytes=10) == "too_large"


@pytest.mark.parametrize(
    "answer",
    [
        [b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nhalf"],
        [b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nha"],
        [b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 1\r\n\r\nx"],
        [b"nonsense\r\n\r\n"],
        [],
    ],
)
def test_broken_answers(serve, answer):
    assert refused(serve(lambda path: answer)) == "unreachable"


@pytest.mark.parametrize("start", [b"HTTP/1.1 200 OK\r\nX: ", b"HTTP/1.1 200 OK\r\n\r\n"])
def test_a_server_that_sends_single_bytes_gets_no_more_time(serve, start):
    def drip(path):
        yield start
        for _ in range(100):
            time.sleep(0.05)
            yield b"x"

    url = serve(drip)
    begin = time.monotonic()
    assert refused(url, seconds=0.5) == "timeout"
    assert time.monotonic() - begin < 2
