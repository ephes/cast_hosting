"""What a taken-over site cannot do. The numbers are those of the list in the README.

``alice.attack(code)`` runs code in the process of Alice's site, with all that the process knows and holds.
"""

import os
import signal
import subprocess
import time
import uuid
from contextlib import suppress
from pathlib import Path

import pytest

# Run by the attacker: turns an attempt into "refused" or what came out of it.
TRY = """
def attempt(what):
    try:
        print("GOT", what())
    except OSError as error:
        print("refused", type(error).__name__)
"""


def status(pid: int) -> dict[str, str]:
    lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    return {name: value.strip() for name, _, value in (line.partition(":") for line in lines)}


def awake(site) -> bool:
    """Whether the site has a process, without waking it."""
    return subprocess.run(["pgrep", "--uid", str(site.uid)], capture_output=True).returncode == 0


def wait_until(condition, seconds: float = 10) -> bool:
    end = time.monotonic() + seconds
    while not (found := condition()) and time.monotonic() < end:
        time.sleep(0.05)
    return bool(found)


# 1. REQUESTS OF OTHERS


def test_1_no_visitor_of_another_site(parent, alice, bob):
    """Accept on every socket that the process holds, while somebody visits Bob with a cookie."""
    visitor = subprocess.Popen(
        ["sh", "-c", "sleep 1; for i in 1 2 3 4 5 6 7 8; do curl -s -m 1 -o /dev/null -b sessionid=of-bob "
         f"http://127.0.0.1:{bob.port}/; done"]
    )  # fmt: skip
    stolen = alice.attack(f"""
import os, select, socket, stat
def is_socket(fd):
    try:
        return stat.S_ISSOCK(os.fstat(fd).st_mode)
    except OSError:
        return False
held = [socket.socket(fileno=os.dup(fd)) for fd in [fd for fd in range(3, 5000) if is_socket(fd)]]
listening = [s for s in held if s.family == socket.AF_INET and s.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)]
print("ports", sorted(s.getsockname()[1] for s in listening))
others = [s for s in listening if s.getsockname()[1] != {alice.port}]
for s in select.select(others, [], [], 4)[0]:
    s.settimeout(2)
    print(s.accept()[0].recv(1000))
""")
    visitor.wait()
    assert stolen == f"ports [{alice.port}]"


@pytest.mark.parametrize("reuse", [False, True])
def test_1_no_port_of_another_site(parent, alice, bob, reuse):
    """Neither the port of a running site nor one that is free at the moment, because its site restarts."""
    result = alice.attack(f"""{TRY}
import socket
def listen(port):
    s = socket.socket()
    if {reuse}:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("127.0.0.1", port))
    s.listen()
    return port
attempt(lambda: listen({bob.port}))
attempt(lambda: listen({bob.port + 50}))
""")
    assert result.splitlines() == ["refused PermissionError"] * 2


def turned_away(make_parent, alice, bob, secret: str, before=lambda: None):
    """Alice's site sleeps and has no place to start, and visitors of hers are sent away."""
    parent = make_parent(alice, bob, options=("--max-awake=1", "--patience=1"))
    alice.get()
    before()
    bob.get()
    assert wait_until(lambda: not awake(alice))
    host = ("-H", f"Host: {bob.name}.example")
    busy = subprocess.Popen(["curl", "-s", "-o", "/dev/null", *host, f"http://127.0.0.1:{bob.port}/slow/?seconds=4"])
    time.sleep(0.5)
    form = ("--data", secret * 1000)
    visitor = ["curl", "-s", "-m", "3", "-i", *form, f"http://127.0.0.1:{alice.port}/"]
    visitors = [subprocess.Popen(visitor, stdout=subprocess.PIPE) for _ in range(5)]
    assert all(b" 503 " in visitor.communicate()[0] for visitor in visitors)
    busy.wait()
    return parent


def test_1_the_parent_keeps_nothing_of_a_visitor_it_turns_away(make_parent, alice, bob):
    """All sites are copies of its memory."""
    secret = uuid.uuid4().hex
    pid = turned_away(make_parent, alice, bob, secret).pid
    searched = 0
    with open(f"/proc/{pid}/mem", "rb", 0) as memory:
        for line in Path(f"/proc/{pid}/maps").read_text().splitlines():
            area, rights, *_ = line.split()
            start, end = (int(number, 16) for number in area.split("-"))
            if rights.startswith("rw"):
                memory.seek(start)
                with suppress(OSError):
                    found = memory.read(end - start)
                    assert secret.encode() not in found
                    searched += len(found)
    assert searched > 1024 * 1024


def test_1_a_site_cannot_make_the_parent_wait(make_parent, alice, bob):
    """The site and the parent share the mode of the port."""
    block = """
import os, stat
for fd in range(3, 5000):
    try:
        if stat.S_ISSOCK(os.fstat(fd).st_mode):
            os.set_blocking(fd, True)
    except OSError:
        pass
"""
    turned_away(make_parent, alice, bob, "x", lambda: alice.attack(block))
    assert bob.get().startswith(bob.name)
    assert alice.get().startswith(alice.name)


# 2. FILES AND DATABASES OF OTHERS


def test_2_no_files_of_another_site(parent, alice, bob):
    bob.get()
    paths = [bob.data / "db.sqlite3", bob.data, bob.data.parent, bob.env]
    result = alice.attack(f"""{TRY}
import os
for path in {[str(path) for path in paths]}:
    attempt(lambda: os.listdir(path) if os.path.isdir(path) else open(path, "rb").read(20))
""")
    assert "GOT" not in result.replace("GOT []", "")  # the covered directory is empty


def test_2_not_even_with_careless_permissions(parent, alice, bob):
    """A restored copy may have lost its permissions."""
    os.chmod(bob.data, 0o777)
    os.chmod(bob.data / "db.sqlite3", 0o666)
    os.chmod(bob.env, 0o666)
    result = alice.attack(f"""{TRY}
attempt(lambda: open("{bob.data}/db.sqlite3", "rb").read(20))
attempt(lambda: open("{bob.env}").read())
""")
    assert "GOT" not in result


def test_2_uncovering_the_files_fails(parent, alice, bob):
    """Also in a user namespace, where the process is root of its own little world."""
    os.chmod(bob.data, 0o777)
    result = alice.attack(f"""
import subprocess, sys
code = '''
import ctypes, os, sys
if sys.argv[1] == "new":
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
libc = ctypes.CDLL(None)
print(libc.umount2(b"{bob.data.parent}", 2), os.path.exists("{bob.data}"))
'''
for world in ("old", "new"):
    print(subprocess.run([sys.executable, "-c", code, world], capture_output=True, text=True).stdout.strip() or "no")
""")
    assert "True" not in result and "0 " not in result


def test_2_no_temporary_files_of_another_site(parent, alice, bob):
    bob.attack("""
import os
for directory in ("/tmp", "/var/tmp", "/dev/shm"):
    with open(f"{directory}/upload-of-bob", "w") as file:
        file.write("draft")
    os.chmod(f"{directory}/upload-of-bob", 0o666)
""")
    result = alice.attack("""
import os
print([name for d in ("/tmp", "/var/tmp", "/dev/shm") for name in os.listdir(d) if "bob" in name])
""")
    assert result == "[]"


# 3. SECRETS OF OTHERS


def memory_contains(pid: int, texts: list[str]) -> list[str]:
    found = set()
    with open(f"/proc/{pid}/mem", "rb", 0) as memory:
        for line in Path(f"/proc/{pid}/maps").read_text().splitlines():
            start, end = (int(part, 16) for part in line.split()[0].split("-"))
            try:
                memory.seek(start)
                block = memory.read(end - start)
            except OSError, ValueError, OverflowError:
                continue  # memory of devices and the kernel
            found |= {text for text in texts if text.encode() in block}
    return sorted(found)


def test_3_memory_knows_nothing_about_others(parent, alice, bob):
    """The site is a copy of the parent's memory, so what the parent knows, a taken-over site knows, too."""
    bob.get()
    names = [bob.secret, bob.name, str(bob.data), str(bob.env), f"database-of-{bob.name}"]
    assert memory_contains(alice.pid(), [alice.secret, *names]) == [alice.secret]


def test_3_no_environment_of_others(parent, alice, bob):
    result = alice.attack(f"""{TRY}
for pid in ({bob.pid()}, {parent.pid}):
    attempt(lambda: open(f"/proc/{{pid}}/environ").read())
""")
    assert "GOT" not in result


# 4. PROCESSES OF OTHERS


def test_4_sees_only_its_own_processes(parent, alice, bob):
    bob.get()
    pids = alice.attack("""
import os
print(*[name for name in os.listdir("/proc") if name.isdecimal()])
""")
    uids = {status(int(pid))["Uid"].split()[0] for pid in pids.split()}
    assert uids == {str(alice.uid)}


def test_4_cannot_touch_others(parent, alice, bob):
    pids = (bob.pid(), parent.pid)
    result = alice.attack(f"""{TRY}
import ctypes, os, signal
libc = ctypes.CDLL(None, use_errno=True)
def trace(pid):
    if libc.ptrace(16, pid, 0, 0):
        raise OSError(ctypes.get_errno(), "ptrace")
for pid in {pids}:
    attempt(lambda: os.kill(pid, signal.SIGTERM))
    attempt(lambda: trace(pid))
    attempt(lambda: open(f"/proc/{{pid}}/mem", "rb"))
""")
    assert "GOT" not in result
    assert (bob.pid(), parent.pid) == pids


def test_4_leaves_nothing_behind(parent, alice):
    """A process that the site started ends with the site, even if it ignores every signal that it can."""
    pid = int(
        alice.attack("""
import subprocess, sys
code = "import os, signal, time; os.setsid(); signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True)"
code += "; time.sleep(60)"
process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
process.stdout.read(1)
print(process.pid)
""")
    )
    os.kill(alice.pid(), signal.SIGTERM)
    assert wait_until(lambda: not Path(f"/proc/{pid}").exists())


# 5. THE PARENT AND ITS RIGHTS


def test_5_has_no_rights(parent, alice):
    state = status(alice.pid())
    assert set(state["Uid"].split()) == {str(alice.uid)}
    assert state["Groups"] == ""
    assert [int(state[name], 16) for name in ("CapInh", "CapPrm", "CapEff", "CapAmb")] == [0] * 4
    assert state["NoNewPrivs"] == "1"


def test_5_cannot_become_root(parent, alice):
    result = alice.attack(f"""{TRY}
import os
attempt(lambda: os.setuid(0))
attempt(lambda: os.setresuid(0, 0, 0))
attempt(lambda: os.setgid(0))
attempt(lambda: os.setgroups([0]))
""")
    assert "GOT" not in result


def open_in(pid: int) -> set[str]:
    found = set()
    for entry in Path(f"/proc/{pid}/fd").iterdir():
        with suppress(FileNotFoundError):  # closed meanwhile
            found.add(os.readlink(entry))
    return found


def test_5_holds_nothing_of_the_parent(parent, alice, bob):
    """Seen from outside: its own port, 16 bytes of state, its log and what its own server opened."""
    bob.get()
    pid = alice.pid()
    open_files = open_in(pid)
    shared = {name for name in open_in(parent.pid) & open_files if name.startswith(("socket:", "pipe:"))}
    assert len(shared) == 1, "only the listening socket"
    assert " rw-s " not in Path(f"/proc/{pid}/maps").read_text()
    known = ("socket:", "pipe:", "anon_inode:", "/dev/null", "/memfd:state", "/tmp/", str(alice.data))
    assert [name for name in open_files if not name.startswith(known) and "/data/" not in name] == []


def test_5_cannot_mislead_the_parent(parent, alice, bob):
    """The state is all that the parent reads from a site. It takes 16 bytes of rubbish and never more."""
    result = alice.attack(f"""{TRY}
import os
state = [fd for fd in range(3, 100) if os.path.exists(f"/proc/self/fd/{{fd}}")
         and "memfd" in os.readlink(f"/proc/self/fd/{{fd}}")]
print(len(state))
attempt(lambda: os.ftruncate(state[0], 1 << 30))
attempt(lambda: os.pwrite(state[0], b"x" * 100, 16))
print(os.pwrite(state[0], bytes([255] * 16), 0))
""")
    assert result.splitlines() == ["1", "refused PermissionError", "refused PermissionError", "16"]
    assert bob.get().startswith(bob.name)


def test_5_cannot_disturb_the_parent(parent, alice, bob):
    """A closed listening socket and one crash after another: Bob does not notice, and the parent lives on."""
    before = parent.pid
    with suppress(OSError):
        alice.attack("""
import os, socket
for fd in range(3, 100):
    try:
        s = socket.socket(fileno=os.dup(fd))
        if s.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
            s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
os.abort()
""")
    for _ in range(30):
        assert bob.get().startswith(bob.name)
        time.sleep(0.1)
    assert parent.pid == before


def test_5_ends_with_the_parent(parent, alice):
    """Otherwise it could stay without limits and supervision."""
    alice.attack("""
import ctypes, gc, signal
from gunicorn.workers.base import Worker
ctypes.CDLL(None).signal(signal.SIGTERM, 1)
for worker in [thing for thing in gc.get_objects() if isinstance(thing, Worker)]:
    worker.is_parent_alive = lambda: True
""")
    pid = alice.pid()
    os.kill(parent.pid, signal.SIGKILL)
    assert wait_until(lambda: not Path(f"/proc/{pid}").exists(), 3)


# 6. LIMITS AND LOGS


def test_6_memory_ends_only_the_greedy_site(make_parent, alice, bob):
    make_parent(alice, bob, options=("--memory-max=200M",))
    pid = bob.pid()
    with pytest.raises(OSError):
        alice.attack("print(len(b'x' * (400 << 20)))")
    assert bob.pid() == pid
    assert alice.attack("print(1)", timeout=20) == "1"


def test_6_busy_site_leaves_time_for_others(parent, alice, bob):
    """More busy processes than processors."""
    bob.get()
    started = alice.attack("""
import os, subprocess, sys
number = min(4 * os.cpu_count(), 100)
busy = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(number)]
print(all(process.poll() is None for process in busy))
""")
    assert started == "True"
    begin = time.monotonic()
    for _ in range(50):
        bob.get()
    assert (time.monotonic() - begin) / 50 < 0.1


def test_6_cannot_leave_its_limits(parent, alice, bob):
    bob.get()
    group = Path("/sys/fs/cgroup", Path(f"/proc/{alice.pid()}/cgroup").read_text().strip().removeprefix("0::/"))
    result = alice.attack(f"""{TRY}
import os
for path in ("{group}/memory.max", "{group.parent}/cgroup.procs", "{group.parent}/site-{bob.port}/cgroup.procs"):
    attempt(lambda: open(path, "w").write(str(os.getpid())))
""")
    assert "GOT" not in result
    assert "max" not in [(group / name).read_text().strip() for name in ("memory.max", "pids.max")]


def test_6_cannot_write_as_another_site(parent, alice):
    """The journal notes the user of the site with every line."""
    line = f"payment-{uuid.uuid4().hex}"
    alice.attack(f"import os; os.write(2, b'{line} failed\\n')")
    entry = ""

    def written() -> bool:
        nonlocal entry
        subprocess.run(["journalctl", "--sync"], check=True)
        entry = subprocess.run(
            ["journalctl", "--no-pager", "-n", "50", "-o", "json", "--output-fields=_UID,MESSAGE",
             f"_UID={alice.uid}"],
            capture_output=True, text=True,
        ).stdout  # fmt: skip
        return line in entry

    assert wait_until(written)
