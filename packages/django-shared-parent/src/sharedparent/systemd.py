"""What the parent needs from systemd: messages, sockets that survive it, limits and a journal per site."""

import os
import socket
from pathlib import Path

PREFIX = "port-"


def notify(message: str, *fds: int) -> None:
    """``sd_notify``. Nothing happens without systemd."""
    if address := os.environ.get("NOTIFY_SOCKET"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as notifier:
            notifier.connect(address.replace("@", "\0", 1) if address.startswith("@") else address)
            socket.send_fds(notifier, [message.encode()], fds)


def store(port: int, fd: int) -> None:
    """Systemd keeps the port open while the parent restarts: visitors wait, and nobody else can take it."""
    notify(f"FDSTORE=1\nFDNAME={PREFIX}{port}", fd)


def forget(port: int) -> None:
    notify(f"FDSTOREREMOVE=1\nFDNAME={PREFIX}{port}")


def stored() -> dict[int, int]:
    """The listening sockets that systemd kept from an earlier parent, by port."""
    if os.environ.pop("LISTEN_PID", "") != str(os.getpid()):
        return {}
    names = os.environ.pop("LISTEN_FDNAMES", "").split(":")
    os.environ.pop("LISTEN_FDS", None)
    found: dict[int, int] = {}
    for fd, name in enumerate(names, start=3):
        port = int(name.removeprefix(PREFIX))
        if port in found:  # stored twice
            os.close(fd)
        else:
            os.set_inheritable(fd, False)
            found[port] = fd
    return found


def journal(name: str) -> int:
    """A journal stream of the calling process. The journal notes the user who opened it, so nobody can forge it."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC) as stream:
        stream.connect("/run/systemd/journal/stdout")
        # Name, unit, priority "info", then: read levels like <3>, and forward to nobody.
        stream.sendall(f"{name}\n\n6\n1\n0\n0\n0\n".encode())
        return stream.detach()


class Limits:
    """A cgroup for each site below the one of the parent (``Delegate=yes``, ``DelegateSubgroup=parent``).

    All of them get the same share of the processors when these are busy.
    """

    def __init__(self, memory_max: str, pids_max: int) -> None:
        own = Path("/proc/self/cgroup").read_text().strip().removeprefix("0::/")
        self.root = Path("/sys/fs/cgroup", own).parent
        self.values = {
            "memory.max": memory_max,
            "memory.swap.max": "0",
            "memory.oom.group": "1",
            "pids.max": str(pids_max),
        }
        (self.root / "cgroup.subtree_control").write_text("+cpu +memory +pids")

    def path(self, port: int) -> Path:
        return self.root / f"site-{port}"

    def prepare(self, port: int) -> None:
        self.path(port).mkdir(exist_ok=True)
        for name, value in self.values.items():
            (self.path(port) / name).write_text(value)

    def join(self, port: int) -> None:
        (self.path(port) / "cgroup.procs").write_text("0")

    def kill(self, port: int) -> None:
        """End whatever the site started and left behind."""
        (self.path(port) / "cgroup.kill").write_text("1")
