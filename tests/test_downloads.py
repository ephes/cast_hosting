"""The site under the real server: files go out without keeping one of its few threads."""

import http.client
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
AUDIO = random.Random(1).randbytes(8 * 1024 * 1024)  # more than the buffers of a connection hold
THREADS = 2


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(scope="module")
def make_server(tmp_path_factory):
    processes = []
    empty = tmp_path_factory.mktemp("empty")
    site = {"SITE_URL": "http://127.0.0.1", "DJANGO_SECRET_KEY": "test", "DJANGO_READ_DOT_ENV_FILE": "false"}
    migrate = [sys.executable, "manage.py", "migrate", "--noinput"]
    environment = {"PATH": os.environ["PATH"], "DATA_DIR": str(empty), **site}
    subprocess.run(migrate, cwd=ROOT, env=environment, check=True, capture_output=True)

    def start(*options: str, stalled: float = 600) -> int:
        data, port = shutil.copytree(empty, tmp_path_factory.mktemp("data") / "site"), free_port()
        (data / "media").mkdir()
        (data / "media" / "a.mp3").write_bytes(AUDIO)
        (data / "media" / "small.txt").write_bytes(b"small")
        environment = {"PATH": os.environ["PATH"], "DATA_DIR": str(data), **site}
        environment["SITE_URL"] = f"http://127.0.0.1:{port}"
        run = f"import sharedparent.files as f; f.STALLED = {stalled}; from gunicorn.app.wsgiapp import run; run()"
        command = [sys.executable, "-c", run, "config.wsgi:application", f"--bind=127.0.0.1:{port}"]
        command += ["--workers=1", f"--threads={THREADS}", "--no-control-socket", *options]
        process = subprocess.Popen(command, cwd=ROOT, env=environment)
        processes.append(process)
        for _ in range(300):
            try:
                socket.create_connection(("127.0.0.1", port)).close()
                break
            except OSError:
                assert process.poll() is None
                time.sleep(0.1)
        return port

    yield start
    for process in processes:
        process.send_signal(signal.SIGKILL)  # the arbiter ends without waiting for downloads that a test left
        process.wait()


@pytest.fixture(scope="module")
def port(make_server):
    return make_server()


def listen(port: int, count: int) -> list[socket.socket]:
    """Listeners who ask for the audio and then take nothing more than its first bytes."""
    listeners = []
    for _ in range(count):
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 * 1024)
        listener.settimeout(20)
        listener.connect(("127.0.0.1", port))
        listener.sendall(f"GET /media/a.mp3 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        listeners.append(listener)
    return listeners


def get(connection: http.client.HTTPConnection, path: str, method: str = "GET", **headers: str):
    connection.request(method, path, headers=headers)
    answer = connection.getresponse()
    return answer, answer.read()


def ask(port: int, path: str, timeout: float = 20) -> bytes:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        return get(connection, path)[1]
    finally:
        connection.close()


@pytest.fixture
def slow_listeners():
    opened = []

    def start(port: int, count: int) -> list[socket.socket]:
        listeners = listen(port, count)
        opened.extend(listeners)
        assert all(listener.recv(15) == b"HTTP/1.1 200 OK" for listener in listeners)
        return listeners

    yield start
    for listener in opened:
        listener.close()


def test_slow_listeners_leave_the_site_to_others(port, slow_listeners):
    listeners = slow_listeners(port, 20 * THREADS)
    assert ask(port, "/media/small.txt") == b"small"
    assert ask(port, "/media/a.mp3") == AUDIO
    # Who was slow still gets everything.
    for listener in listeners[:3]:
        content = b""
        while not content.endswith(AUDIO):
            assert (more := listener.recv(1024 * 1024))
            content += more
        assert content.partition(b"\r\n\r\n")[2] == AUDIO


def test_without_this_worker_they_would_not(make_server, slow_listeners):
    port = make_server("--worker-class=gthread")
    slow_listeners(port, THREADS)
    with pytest.raises(TimeoutError):
        ask(port, "/media/small.txt", timeout=2)


def test_one_connection_for_many_answers(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    connection.connect()
    first = connection.sock
    for _ in range(2):
        answer, content = get(connection, "/media/a.mp3")
        assert (answer.status, content) == (200, AUDIO)
        assert answer.headers["Content-Length"] == str(len(AUDIO))
        assert answer.headers["Content-Type"] == "audio/mpeg"

        answer, content = get(connection, "/media/a.mp3", Range="bytes=300-5000299")
        assert (answer.status, content) == (206, AUDIO[300:5000300])
        assert answer.headers["Content-Range"] == f"bytes 300-5000299/{len(AUDIO)}"

        answer, content = get(connection, "/media/a.mp3", Range=f"bytes={len(AUDIO)}-")
        assert (answer.status, content) == (416, b"")

        answer, content = get(connection, "/media/a.mp3", method="HEAD")
        assert (answer.status, answer.headers["Content-Length"], content) == (200, str(len(AUDIO)), b"")

        changed = get(connection, "/media/a.mp3", Range="bytes=0-0")[0].headers["Last-Modified"]
        answer, content = get(connection, "/media/a.mp3", **{"If-Modified-Since": changed})
        assert (answer.status, content) == (304, b"")
    assert connection.sock is first
    connection.close()


def test_connection_closes_when_the_listener_wants_it(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    answer, content = get(connection, "/media/a.mp3", Connection="close")
    assert (answer.headers["Connection"], content) == ("close", AUDIO)
    assert connection.sock is None


def test_place_of_a_listener_is_free_again(make_server, slow_listeners):
    """Those who leave, and those who take nothing any more, do not count against the limit of connections."""
    port = make_server("--worker-connections=10", stalled=1)
    for _ in range(3):
        for listener in slow_listeners(port, 9):
            listener.close()
    slow_listeners(port, 9)
    time.sleep(3)  # they are still there, but have not taken a byte
    slow_listeners(port, 9)
    assert ask(port, "/media/small.txt") == b"small"
