"""gunicorn's threaded worker as the server of one site, without gunicorn's own parent process."""

import os
import socket
import time
from collections.abc import Callable
from types import SimpleNamespace

from gunicorn.config import Config
from gunicorn.glogging import Logger

from . import state
from .files import FileWorker

GRACEFUL_SECONDS = 30


class SiteWorker(FileWorker):
    """Tells the parent when it was needed last, and ends when nobody has needed it for ``idle`` seconds."""

    state: int
    idle: float
    last: int

    def set_accept_enabled(self, enabled: bool) -> None:
        super().set_accept_enabled(enabled)
        if not enabled and not self.alive:
            # New visitors shall not wait for the last answers: another process takes over the port.
            for listener in self.sockets:
                listener.close()

    def wait_for_and_dispatch_events(self, timeout: float) -> None:
        super().wait_for_and_dispatch_events(timeout)
        now = time.monotonic_ns()
        if self.nr_conns:
            self.last = now
        state.write(self.state, self.last, self.nr_conns)
        if self.idle and now - self.last > self.idle * 1e9:
            self.alive = False  # a connection that arrives now waits in the socket and wakes the site again


def serve(application: Callable, listener: int, state_fd: int, idle: float, threads: int) -> None:
    config = Config()
    for name, value in {
        "worker_class": "gthread",
        "threads": threads,
        "timeout": 600,
        "graceful_timeout": GRACEFUL_SECONDS,
        # The proxy would hold on to a connection nobody uses, and the site would seem to be needed.
        "keepalive": 0,
        "control_socket_disable": True,
        "forwarder_headers": "",  # by default the proxy may pass on SCRIPT_NAME, which moves the path of a request
        "user": os.getuid(),  # gunicorn took those of the parent as its defaults
        "group": os.getgid(),
    }.items():
        config.set(name, value)
    app = SimpleNamespace(wsgi=lambda: application)
    listeners = [socket.socket(fileno=listener)]
    worker = SiteWorker(0, os.getppid(), listeners, app, config.timeout, config, Logger(config))
    worker.pid, worker.state, worker.idle, worker.last = os.getpid(), state_fd, idle, time.monotonic_ns()
    worker.init_process()
