"""The parent: holds the ports, starts a site when a visitor comes, and does nothing else.

It serves no page and reads nothing that a site wrote except the 16 bytes of ``state``. It knows its sites
only by their ports. Visitors whose site cannot start in time get ``COME_BACK`` from it, whatever they asked for.
"""

import os
import selectors
import signal
import socket
import sys
import time
import traceback
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from . import child, state, systemd
from .options import Options

REST = 2.0  # seconds until a site that broke down may start again
BACKLOG = 2048  # visitors that can wait at the port of a site
RETRY = 10  # seconds until a visitor who was turned away should come back
COME_BACK = (
    "HTTP/1.1 503 Service Unavailable\r\n"
    f"Retry-After: {RETRY}\r\nCache-Control: no-store\r\n"
    "Content-Type: text/html; charset=utf-8\r\nConnection: close\r\n\r\n"
    '<!doctype html><meta name="viewport" content="width=device-width"><title>503</title>'
    "<p>Diese Seite ist gerade überlastet. Bitte in einigen Sekunden neu laden."
    '<p lang="en">This site is busy at the moment. Please reload in a few seconds.'
).encode()
GRACE = 35.0  # for running requests at the end, a little longer than the site gives itself; then it is killed

# Gets the environment of the site, its listening socket, its state and after how many quiet seconds to end.
ServeSite = Callable[[dict[str, str], int, int, float], None]


@dataclass(eq=False)
class Site:
    port: int
    listener: int
    pid: int = 0  # 0: asleep
    state: int = -1
    ends_by: float = 0.0  # was asked to end and is killed at this time
    rests_until: float = 0.0  # broke down
    called: float = 0.0  # when the visitor came for whom the site has to start
    untouched: tuple[int, int] = (0, 0)  # what the state holds until the site answers somebody


def log(message: str) -> None:
    print(f"parent: {message}", file=sys.stderr, flush=True)


def listen(port: int) -> int:
    """Another parent, as it runs as root too, may listen on the same port: so a site can move without a gap."""
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(BACKLOG)
        listener.setblocking(False)
        return listener.detach()


class Parent:
    def __init__(self, options: Options, serve_site: ServeSite) -> None:
        self.options = options
        self.serve_site = serve_site
        self.limits = systemd.Limits(options.memory_max, options.pids_max)
        self.selector = selectors.DefaultSelector()
        self.sites: dict[int, Site] = {}
        self.leaving: dict[int, Site] = {}  # their record is gone, but they still answer somebody
        self.missing: set[int] = set()  # ports that could not be opened
        self.waiting: deque[Site] = deque()  # a visitor is there, the site is not
        self.must_read = self.stopping = False
        self.told = ""

    # PORTS

    def read_sites(self, kept: dict[int, int]) -> None:
        """Open the ports of new sites and let go of those whose record is gone. ``kept``: ports that are open."""
        wanted = {int(path.stem) for path in self.options.sites.glob("*.json") if path.stem.isdecimal()}
        for port in self.sites.keys() - wanted:
            self.leave(self.sites.pop(port))
        self.missing = wanted - self.sites.keys()
        for port in kept.keys() - wanted:
            os.close(kept.pop(port))
            systemd.forget(port)
        self.open_missing(kept)
        for port in self.missing:
            log(f"port {port} is not free, trying again")

    def open_missing(self, kept: dict[int, int]) -> None:
        for port in sorted(self.missing - self.leaving.keys()):
            try:
                listener = kept.pop(port) if port in kept else listen(port)
            except OSError:
                continue  # the others still get theirs
            systemd.store(port, listener)
            self.missing.remove(port)
            self.sites[port] = Site(port, listener)
            self.watch(self.sites[port])

    def leave(self, site: Site) -> None:
        """Close the port at once: from now on another parent gets the visitors, also those who wait here already."""
        self.unwatch(site)
        if site in self.waiting:
            self.waiting.remove(site)
        systemd.forget(site.port)
        os.close(site.listener)
        if site.pid:
            self.end(site)
            self.leaving[site.port] = site

    def watch(self, site: Site) -> None:
        if site.listener not in self.selector.get_map():
            self.selector.register(site.listener, selectors.EVENT_READ, site)

    def turn_away(self, site: Site) -> None:
        """Tell all who wait at the port of a site to come back later."""
        with socket.socket(fileno=os.dup(site.listener)) as listener:
            listener.setblocking(False)  # the site may have changed that
            for _ in range(BACKLOG):  # not for ever, should somebody flood the port
                try:
                    visitor, _ = listener.accept()
                except OSError:  # nobody is left
                    return
                with visitor, suppress(OSError):
                    visitor.setblocking(False)
                    visitor.send(COME_BACK)
                    visitor.shutdown(socket.SHUT_WR)
                    # With something unread, Linux would take the answer back. MSG_TRUNC: it throws the bytes away
                    # itself, so nothing of a visitor gets into the memory that all sites are copied from.
                    visitor.recv(1024 * 1024, socket.MSG_TRUNC)

    def unwatch(self, site: Site) -> None:
        if site.listener in self.selector.get_map():
            self.selector.unregister(site.listener)

    # PROCESSES

    def start(self, site: Site) -> None:
        signals = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
        try:
            self.limits.prepare(site.port)
            site.state = state.create()
            site.untouched = state.read(site.state)
            site.pid = os.fork()
            if site.pid == 0:
                self.run_child(site, signals)
        except Exception as error:  # no memory, too many processes
            if site.state >= 0:
                os.close(site.state)
                site.state = -1
            self.rest(site, str(error))
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, signals)

    def run_child(self, site: Site, signals: set[signal.Signals]) -> None:
        """Never returns: nothing of the parent's loop may run in the process of a site."""
        status = 1
        try:
            signal.set_wakeup_fd(-1)
            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGCHLD):
                signal.signal(number, signal.SIG_DFL)
            self.selector.close()
            signal.pthread_sigmask(signal.SIG_SETMASK, signals)
            env = child.become_site(site.port, site.listener, site.state, self.limits, self.options)
            self.serve_site(env, site.listener, site.state, self.options.idle)
            status = 0
        except SystemExit as end:
            if isinstance(end.code, str):
                print(f"site-{site.port}: {end.code}", file=sys.stderr)
            else:
                status = end.code or 0
        except BaseException:
            traceback.print_exc()
        finally:
            sys.stderr.flush()
            os._exit(status)

    def end(self, site: Site) -> None:
        if site.pid and not site.ends_by:
            os.kill(site.pid, signal.SIGTERM)
            site.ends_by = time.monotonic() + GRACE

    def rest(self, site: Site, reason: str) -> None:
        log(f"port {site.port} broke down ({reason}), next try in {REST:.0f} s")
        site.rests_until = time.monotonic() + REST

    def running(self) -> list[Site]:
        return [site for site in (*self.sites.values(), *self.leaving.values()) if site.pid]

    def reap(self) -> None:
        """Clean up after the sites that ended, and kill those that did not want to."""
        now = time.monotonic()
        for site in self.running():
            if site.ends_by and now > site.ends_by:
                self.limits.kill(site.port)
            pid, status = os.waitpid(site.pid, os.WNOHANG)
            if not pid:
                continue
            self.limits.kill(site.port)
            if state.read(site.state) != site.untouched:
                site.called = 0.0  # it did start
            os.close(site.state)
            asked, site.pid, site.state, site.ends_by = bool(site.ends_by), 0, -1, 0.0
            if self.leaving.get(site.port) is site:
                del self.leaving[site.port]
            elif status and not asked:
                code = os.waitstatus_to_exitcode(status)
                self.rest(site, f"signal {-code}" if code < 0 else f"status {code}")
            else:
                self.watch(site)

    def make_room(self) -> None:
        """Put the sites to sleep that nobody has needed for the longest time, one for each that waits."""
        ending = sum(bool(site.ends_by) for site in self.running())
        quiet = []
        for site in self.running():
            last, connections = state.read(site.state)
            if not connections and not site.ends_by:
                quiet.append((last, site.port))
        for _, port in sorted(quiet)[: max(0, len(self.waiting) - ending)]:
            self.end(self.sites[port])

    # THE LOOP

    def run(self, kept: dict[int, int]) -> None:
        wake_read, wake_write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        signal.set_wakeup_fd(wake_write, warn_on_full_buffer=False)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        signal.signal(signal.SIGHUP, lambda *_: setattr(self, "must_read", True))
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, lambda *_: setattr(self, "stopping", True))
        self.selector.register(wake_read, selectors.EVENT_READ)
        self.read_sites(kept)
        # A port that is taken must not keep the other sites from starting, but whoever adds a site shall notice.
        log(f"ready for {len(self.sites)} sites")
        systemd.notify("READY=1")
        reloading = False
        while not self.stopping:
            if self.must_read:
                self.must_read, reloading = False, True
                systemd.notify(f"RELOADING=1\nMONOTONIC_USEC={time.monotonic_ns() // 1000}")
                self.read_sites({})
            if reloading and not self.leaving and not self.missing:
                reloading = False
                log(f"ready for {len(self.sites)} sites")
                systemd.notify("READY=1")
            for key, _ in self.selector.select(self.pause()):
                if key.data is None:
                    os.read(wake_read, 4096)
                else:
                    self.unwatch(key.data)
                    self.waiting.append(key.data)
                    key.data.called = key.data.called or time.monotonic()
            self.step()
        self.stop()

    def pause(self) -> float | None:
        """Seconds until something has to be done without an event."""
        if self.waiting:
            return 0.05
        times = [site.rests_until for site in self.sites.values()] + [site.ends_by for site in self.running()]
        times += [site.called + self.options.patience for site in self.sites.values() if site.called and not site.pid]
        soonest = min(filter(None, times), default=None)
        waits = None if soonest is None else max(0.01, soonest - time.monotonic())
        return min(1.0, waits or 1.0) if self.missing else waits

    def step(self) -> None:
        self.reap()
        if self.missing:
            self.open_missing({})
        now = time.monotonic()
        for site in self.sites.values():
            if site.rests_until and site.rests_until <= now:
                site.rests_until = 0.0
                self.watch(site)
            if site.called and not site.pid and now >= site.called + self.options.patience:
                self.turn_away(site)
                # While it waits or rests, nobody tells who comes next.
                site.called = now if site.rests_until or site in self.waiting else 0.0
        awake = len(self.running())
        while self.waiting and awake < self.options.max_awake:
            self.start(self.waiting.popleft())
            awake += 1
        if self.waiting:
            self.make_room()
        text = f"STATUS={awake} awake, {len(self.sites)} sites"
        if text != self.told:
            self.told = text
            systemd.notify(text)

    def stop(self) -> None:
        """Let running requests finish. Systemd keeps the ports open, so the next parent answers who comes now."""
        systemd.notify("STOPPING=1")
        while self.running():
            for site in self.running():
                self.end(site)
            time.sleep(0.01)
            self.reap()
