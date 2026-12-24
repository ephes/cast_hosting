"""Waking, sleeping, limits, crashes and moving."""

import http.client
import json
import os
import signal
import socket
import threading
import time
import urllib.error
from pathlib import Path

import pytest
from conftest import PORT, Site
from test_isolation import awake, wait_until


def test_each_site_has_its_own_values(parent, alice, bob):
    assert not awake(alice) and not awake(bob)
    answers = [site.get().split() for site in (alice, bob, alice)]
    names = [site.name for site in (alice, bob, alice)]
    assert [answer[:2] for answer in answers] == [[name, f"database-of-{name}"] for name in names]
    assert answers[0][3] == answers[2][3] != answers[1][3]
    assert alice.attack("from django.core.cache import cache; cache.set('a', 1); print(cache.get('a'))") == "1"
    assert bob.attack("from django.core.cache import cache; print(cache.get('a'))") == "None"


def test_sleeps_and_wakes(make_parent, alice):
    parent = make_parent(alice, options=("--idle=1",))
    first = alice.pid()
    assert wait_until(lambda: not awake(alice))
    assert wait_until(lambda: "0 awake, 1 sites" in parent.show("StatusText"))
    assert alice.pid() != first


def test_a_slow_answer_keeps_a_site_awake(make_parent, alice):
    make_parent(alice, options=("--idle=1",))
    assert alice.get("/slow/?seconds=4").startswith(alice.name)


def test_slow_listeners_leave_the_threads_to_others(make_parent, alice):
    make_parent(alice, options=("--idle=1",))
    pid = alice.pid()
    (alice.data / "audio.mp3").write_bytes(os.urandom(1024 * 1024) * 16)
    os.chmod(alice.data / "audio.mp3", 0o644)
    listeners = []
    for _ in range(40):
        listener = socket.create_connection(("127.0.0.1", alice.port), timeout=8)
        listener.sendall(f"GET /audio/ HTTP/1.1\r\nHost: {alice.name}.example\r\n\r\n".encode())
        listeners.append(listener)
    assert all(listener.recv(15) == b"HTTP/1.1 200 OK" for listener in listeners)
    assert alice.pid() == pid
    time.sleep(3)
    assert alice.pid() == pid  # a listener who takes nothing keeps the site awake
    for listener in listeners:
        listener.close()
    assert wait_until(lambda: not awake(alice))


def test_more_sites_than_may_be_awake(make_parent):
    """Everybody gets an answer; who was quiet for the longest time makes room."""
    sites = [Site(f"site{number}", PORT + 10 + number) for number in range(6)]
    make_parent(*sites, options=("--max-awake=2",))
    for site in [*sites, *sites]:
        assert site.get().startswith(site.name)
        assert sum(awake(other) for other in sites) <= 2
    answers = []
    threads = [
        threading.Thread(target=lambda site=site: answers.append(site.get("/slow/?seconds=0.5"))) for site in sites
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(answers) == 6


def test_an_open_connection_without_a_request_keeps_no_place(make_parent, alice, bob):
    """A proxy keeps connections open for later."""
    make_parent(alice, bob, options=("--max-awake=1",))
    proxy = http.client.HTTPConnection("127.0.0.1", alice.port, timeout=8)
    proxy.request("GET", "/", headers={"Host": f"{alice.name}.example"})
    assert proxy.getresponse().read().decode().startswith(alice.name)
    before = time.monotonic()
    assert bob.get().startswith(bob.name)
    assert time.monotonic() - before < 1
    proxy.close()


def test_who_waits_too_long_is_told_to_come_back(make_parent, alice, bob):
    make_parent(alice, bob, options=("--max-awake=1", "--patience=1"))
    busy = threading.Thread(target=lambda: bob.get("/slow/?seconds=4"))
    busy.start()
    time.sleep(0.5)
    for data in (None, b"x" * 100_000):
        before = time.monotonic()
        with pytest.raises(urllib.error.HTTPError) as error:
            alice.get(data=data)
        assert error.value.code == 503 and error.value.headers["Retry-After"] == "10"
        assert "neu laden" in error.value.read().decode()
        assert time.monotonic() - before < 1.5
    busy.join()
    assert alice.get().startswith(alice.name)
    time.sleep(1.5)
    assert alice.get().startswith(alice.name)


@pytest.mark.parametrize("patience", [1, 3])
def test_visitors_of_a_broken_site_do_not_wait_for_ever(make_parent, alice, bob, patience):
    """The time to start and to rest (two seconds) counts, however often the site tries."""
    make_parent(alice, bob, options=(f"--patience={patience}",))
    alice.write_env(STRUCTURE="other")
    for _ in range(2):
        before = time.monotonic()
        with pytest.raises(urllib.error.HTTPError) as error:
            alice.get()
        assert error.value.code == 503
        assert time.monotonic() - before < patience + 0.7
    alice.write_env()
    time.sleep(patience + 2.5)  # who comes later has nothing to do with who was turned away
    assert alice.get().startswith(alice.name)


def test_a_site_that_does_not_start_disturbs_nobody(parent, alice, bob):
    pid = bob.pid()
    alice.write_env(STRUCTURE="other")
    with pytest.raises(OSError):
        alice.get(timeout=3)
    assert "STRUCTURE" in parent.log()
    assert bob.pid() == pid
    alice.write_env()
    assert alice.get().startswith(alice.name)


def test_a_site_without_a_user_of_its_own_does_not_start(make_parent, alice):
    parent = make_parent(alice)
    record = parent.records / f"{alice.port}.json"
    for user in ("root", "nobody"):
        record.write_text(json.dumps({**json.loads(record.read_text()), "user": user}))
        with pytest.raises(OSError):
            alice.get(timeout=1)
    assert "user of its own" in parent.log()


def test_a_crash_ends_only_this_site(parent, alice, bob):
    pid = bob.pid()
    with pytest.raises(OSError):
        alice.attack("import os; os.abort()")
    assert bob.pid() == pid
    assert alice.get().startswith(alice.name)


class Visitors:
    """Somebody opens the page again and again. Counts what went wrong."""

    def __init__(self, site: Site) -> None:
        self.site, self.answers, self.errors, self.done = site, 0, [], False
        self.thread = threading.Thread(target=self.run)

    def run(self) -> None:
        while not self.done:
            try:
                self.site.get()
                self.answers += 1
            except OSError as error:
                self.errors.append(error)

    def __enter__(self) -> Visitors:
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.done = True
        self.thread.join()


def test_visitors_wait_while_the_parent_restarts(parent, alice):
    alice.get()
    with Visitors(alice) as visitors:
        old = parent.pid
        os.system(f"systemctl restart {parent.unit}")
        assert parent.pid != old
        alice.get()
    assert visitors.answers and not visitors.errors


def test_ports_stay_open_when_the_parent_dies(parent, alice):
    old = parent.pid
    os.kill(old, signal.SIGKILL)
    assert alice.get().startswith(alice.name)
    assert parent.pid != old


def test_moves_to_another_parent_without_a_gap(make_parent, alice, bob):
    old = make_parent(alice, bob, name="a")
    new = make_parent(name="b")
    pid = bob.pid()
    with Visitors(alice) as visitors:
        for _ in range(3):
            for source, target in ((old, new), (new, old)):
                target.add(alice)
                target.reload()
                source.remove(alice)
                source.reload()
                assert f"{alice.port}" not in str([site for site in source.records.iterdir()])
                assert int(Path(f"/proc/{alice.pid()}/status").read_text().split("PPid:")[1].split()[0]) == target.pid
    assert visitors.answers and not visitors.errors
    assert bob.pid() == pid


def test_a_parent_waits_for_a_port_that_is_taken(make_parent, alice, bob):
    """The other sites run, and whoever adds the site learns that it does not."""
    with socket.create_server(("127.0.0.1", alice.port)):
        parent = make_parent(bob)
        assert bob.get().startswith(bob.name)
        alice.create()
        parent.add(alice)
        reload = threading.Thread(target=parent.reload)
        reload.start()
        time.sleep(1)
        assert reload.is_alive()
        assert bob.get().startswith(bob.name)
    reload.join(timeout=5)
    assert not reload.is_alive()
    assert alice.get().startswith(alice.name)


def test_a_waiting_visitor_moves_along(make_parent, alice, bob):
    """The site sleeps, and there is no room to wake it: the other parent answers instead."""
    old = make_parent(alice, bob, name="a", options=("--max-awake=1",))
    new = make_parent(name="b")
    answers = []
    busy = threading.Thread(target=lambda: bob.get("/slow/?seconds=4"))
    visitor = threading.Thread(target=lambda: answers.append(alice.get()))
    busy.start()
    time.sleep(0.5)
    visitor.start()
    time.sleep(0.5)
    new.add(alice)
    new.reload()
    old.remove(alice)
    old.reload()
    visitor.join(timeout=2)
    assert answers and answers[0].startswith(alice.name)
    busy.join()


def test_the_garbage_collector_works_again(parent, alice):
    assert alice.attack("import gc; print(gc.isenabled(), gc.get_freeze_count() > 10000)") == "True True"


def test_nothing_of_the_template_stays_in_the_memory_cache(parent, alice):
    code = "from django.core.cache.backends import locmem; print([len(cache) for cache in locmem._caches.values()])"
    assert alice.attack(code) == "[0]"


def test_a_long_answer_ends_before_the_site_leaves(parent, alice, bob):
    answers = []
    thread = threading.Thread(target=lambda: answers.append(alice.get("/slow/?seconds=3")))
    thread.start()
    time.sleep(1)
    parent.remove(alice)
    reload = threading.Thread(target=parent.reload)
    reload.start()
    time.sleep(0.3)
    assert bob.get().startswith(bob.name)  # was asleep: the parent does not stand still meanwhile
    assert reload.is_alive()
    reload.join()
    thread.join()
    assert answers[0].startswith(alice.name)
    with pytest.raises(ConnectionRefusedError):
        os_connect(alice.port)


def os_connect(port: int) -> None:
    socket.create_connection(("127.0.0.1", port), timeout=1).close()


def test_quotes_in_the_environment_are_refused(parent, alice):
    alice.write_env(OTHER='"quoted"')
    with pytest.raises(OSError):
        alice.get(timeout=1)
    assert "without quotes" in parent.log()
