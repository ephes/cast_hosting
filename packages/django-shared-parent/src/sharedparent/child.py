"""From a copy of the parent to the process of one site.

The order matters: everything that needs root comes first, then the process gives up its rights for good, and
only then it reads settings and answers requests. See "What a taken-over site cannot do" in the README.
"""

import json
import os
import pwd
import shutil
import signal
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from . import linux, systemd
from .options import Options

TEMPORARY = ("/dev/shm", "/var/tmp", "/tmp")  # /tmp last: the site's own directory lies in it


@dataclass(frozen=True)
class Record:
    """What root wrote down about a site. The parent never reads it, so no site finds the others' names in memory."""

    user: str
    data: str
    env: str

    @classmethod
    def read(cls, path: Path) -> Record:
        return cls(**json.loads(path.read_text()))


def close_files(keep: set[int]) -> None:
    """Close everything the parent had open: sockets of other sites, states, pipes."""
    for fd in {int(name) for name in os.listdir("/proc/self/fd")} - keep:
        with suppress(OSError):  # the one that listed the directory
            os.close(fd)


def read_env(path: str) -> dict[str, str]:
    """``NAME=value`` in each line, as systemd reads it. Quotes would mean something else there."""
    env = {}
    for line in Path(path).read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, equals, value = line.partition("=")
        if not equals or value[:1] in {'"', "'"}:
            raise ValueError(f"{path}: every line has to be NAME=value without quotes")
        env[name] = value
    return env


def enclose(record: Record, account: pwd.struct_passwd, port: int, options: Options) -> None:
    """Give the process its own view of the file system: only its own data, temporary files and processes."""
    os.unshare(os.CLONE_NEWNS)
    linux.mount(None, "/", None, linux.MS_REC | linux.MS_PRIVATE)
    linux.mount(record.data, str(options.data), None, linux.MS_BIND)
    temporary = f"/tmp/site-{port}"
    shutil.rmtree(temporary, ignore_errors=True)
    os.mkdir(temporary, 0o700)
    os.chown(temporary, account.pw_uid, account.pw_gid)
    for directory in TEMPORARY:
        linux.mount(temporary, directory, None, linux.MS_BIND)
    for directory in options.hide:
        flags = linux.MS_RDONLY | linux.MS_NOSUID | linux.MS_NODEV | linux.MS_NOEXEC
        linux.mount("none", str(directory), "tmpfs", flags, "size=4k,mode=555")
    flags = linux.MS_NOSUID | linux.MS_NODEV | linux.MS_NOEXEC
    linux.mount("proc", "/proc", "proc", flags, "hidepid=invisible")


def give_up_rights(account: pwd.struct_passwd) -> None:
    os.setgroups([])
    os.setresgid(account.pw_gid, account.pw_gid, account.pw_gid)
    os.setresuid(account.pw_uid, account.pw_uid, account.pw_uid)
    linux.prctl(linux.PR_SET_NO_NEW_PRIVS, 1)
    linux.forbid_new_ports()
    # Only now: Linux forgets it when the user changes.
    linux.prctl(linux.PR_SET_PDEATHSIG, signal.SIGKILL)


def become_site(port: int, listener: int, state: int, limits: systemd.Limits, options: Options) -> dict[str, str]:
    """Turn this copy of the parent into the process of one site and return the environment of the site."""
    parent = os.getppid()
    close_files({0, 1, 2, listener, state})
    record = Record.read(options.sites / f"{port}.json")
    account = pwd.getpwnam(record.user)
    if account.pw_uid == 0 or os.stat(record.data).st_uid != account.pw_uid:
        raise PermissionError(f"the site needs a user of its own who owns {record.data}")
    env = read_env(record.env)
    limits.join(port)
    enclose(record, account, port, options)
    give_up_rights(account)
    if os.getppid() != parent:
        raise SystemExit("the parent is gone")
    stream = systemd.journal(record.user)
    os.dup2(stream, 1)
    os.dup2(stream, 2)
    os.close(stream)
    linux.prctl(linux.PR_SET_NAME, f"site-{port}".encode())
    os.umask(0o077)
    basic = {name: os.environ[name] for name in ("PATH", "LANG", "PYTHONDONTWRITEBYTECODE") if name in os.environ}
    return basic | env | {"HOME": str(options.data), "DATA_DIR": str(options.data)}
