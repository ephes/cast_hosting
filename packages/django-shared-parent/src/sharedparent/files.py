"""gunicorn's threaded worker, but a download does not keep one of its threads.

A site has few threads, and with gunicorn alone an audio file occupies one until the listener has loaded all of
it: four slow listeners, and nobody else gets a page. Here a thread is only needed to answer the request: the
application says who may have which file and writes the headers. Then the file goes out in the background, each
time as much as the connection takes at the moment (``sendfile``, so its content never gets into Python), and one
that waits for a slow listener costs two file descriptors and a small buffer.

This concerns every answer with an open file and a ``Content-Length``, in Django a ``FileResponse``. Everything
else is sent as before. The worker speaks HTTP/1.1 to a reverse proxy, without TLS.
"""

import os
import resource
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from selectors import EVENT_WRITE
from typing import Any

from gunicorn.workers.gthread import TConn, ThreadWorker

# The disk may be slow, never the listener: nothing here waits for a connection.
SENDERS = 2
AT_ONCE = 4 * 1024 * 1024  # bytes until it is the turn of another download
# Many slow listeners must not fill the memory of the site. Linux doubles it.
SEND_BUFFER = 128 * 1024
STALLED = 600.0  # seconds without a byte until a listener is given up


@dataclass(eq=False)
class Download:
    file: int
    offset: int
    left: int
    keepalive: bool = False

    @classmethod
    def of(cls, file: Any, length: int) -> Download | None:
        """The next ``length`` bytes of an open file, or nothing when it is none of the operating system."""
        try:
            descriptor = os.dup(file.fileno())
        except AttributeError, OSError:  # OSError: also io.UnsupportedOperation
            return None
        try:
            return cls(descriptor, os.lseek(descriptor, 0, os.SEEK_CUR), length)
        except OSError:  # a pipe
            os.close(descriptor)
            return None

    def send(self, connection: socket.socket) -> bool:
        """Send what the connection takes without waiting. True: that was all."""
        end = self.offset + min(self.left, AT_ONCE)
        while self.offset < end:
            try:
                sent = os.sendfile(connection.fileno(), self.file, self.offset, end - self.offset)
            except BlockingIOError:
                return False
            if not sent:
                raise EOFError("the file has become shorter")
            self.offset += sent
            self.left -= sent
        return not self.left

    def close(self) -> None:
        os.close(self.file)


def allow_open_files(wanted: int) -> None:
    """systemd's usual limit of 1024 would end the worker at about 500 downloads."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY:
        wanted = min(wanted, hard)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


class FileWorker(ThreadWorker):
    """All but ``handle`` and ``answer`` runs in the main thread, as in gunicorn."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.senders = ThreadPoolExecutor(SENDERS, thread_name_prefix="sender")
        self.answered = threading.local()
        self.downloads: dict[TConn, Download] = {}
        self.waiting: dict[TConn, float] = {}  # for room in the connection, until when; the oldest first

    def init_process(self) -> None:
        allow_open_files(2 * self.worker_connections + 256)
        super().init_process()

    def load_wsgi(self) -> None:
        super().load_wsgi()
        self.wsgi = partial(self.answer, self.wsgi)

    # IN A THREAD

    def answer(self, application: Callable, environ: dict[str, Any], start_response: Callable) -> Any:
        """The answer of the application, without its body if that is a file."""
        status, length = "", ""

        def start(line: str, headers: list[tuple[str, str]], exc_info: Any = None) -> Callable:
            nonlocal status, length
            status, length = line, next((value for name, value in headers if name.lower() == "content-length"), "")
            return start_response(line, headers, exc_info)

        body = application(environ, start)
        if (
            isinstance(body, environ["wsgi.file_wrapper"])
            and environ["REQUEST_METHOD"] == "GET"
            and status[:3] in ("200", "206")
            and length.isdecimal()
            and (download := Download.of(body.filelike, int(length)))
        ):
            # The request ends here, with its database connection and all; the download has the file for itself.
            try:
                body.close()
            except BaseException:
                download.close()
                raise
            self.answered.download = download
            return ()
        return body

    def handle(self, conn: TConn) -> Any:
        keepalive = super().handle(conn)
        if download := vars(self.answered).pop("download", None):
            download.keepalive = keepalive
            self.downloads[conn] = download
        return keepalive

    # IN THE MAIN THREAD

    def finish_request(self, conn: TConn, fs: Future) -> None:
        if conn not in self.downloads:
            super().finish_request(conn, fs)
            return
        try:
            conn.sock.setblocking(False)
            conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
        except OSError:  # the listener is gone already
            self.give_up(conn)
        else:
            self.send(conn)

    def send(self, conn: TConn) -> None:
        sending = self.senders.submit(self.downloads[conn].send, conn.sock)
        sending.add_done_callback(lambda result: self.method_queue.defer(self.sent, conn, result))

    def sent(self, conn: TConn, result: Future) -> None:
        if error := result.exception():
            self.log.debug("A download ended early: %s", error)
            self.give_up(conn)
        elif not result.result():
            self.waiting[conn] = time.monotonic() + STALLED
            self.poller.register(conn.sock, EVENT_WRITE, partial(self.on_room, conn))
        elif self.downloads[conn].keepalive:
            self.downloads.pop(conn).close()
            super().finish_request(conn, result)  # True, as from a request that keeps its connection
        else:
            self.give_up(conn)

    def on_room(self, conn: TConn, _socket: socket.socket) -> None:
        self.poller.unregister(conn.sock)
        del self.waiting[conn]
        self.send(conn)

    def give_up(self, conn: TConn) -> None:
        self.downloads.pop(conn).close()
        self.nr_conns -= 1
        conn.close()

    def murder_pending(self) -> None:
        super().murder_pending()
        while self.waiting:
            conn, until = next(iter(self.waiting.items()))
            if until > time.monotonic():
                break
            del self.waiting[conn]
            with suppress(OSError, KeyError, ValueError):
                self.poller.unregister(conn.sock)
            self.give_up(conn)
