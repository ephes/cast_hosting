"""The few Linux calls that Python does not have."""

import ctypes
import os

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_BIND, MS_REC, MS_PRIVATE = 4096, 16384, 1 << 18
PR_SET_PDEATHSIG, PR_SET_NAME, PR_SET_NO_NEW_PRIVS = 1, 15, 38
# Same numbers on x86-64 and ARM.
SYS_LANDLOCK_CREATE_RULESET, SYS_LANDLOCK_RESTRICT_SELF = 444, 446
LANDLOCK_ACCESS_NET_BIND_TCP = 1

libc = ctypes.CDLL(None, use_errno=True)


def _check(result: int, what: str) -> int:
    if result < 0:
        number = ctypes.get_errno()
        raise OSError(number, f"{what}: {os.strerror(number)}")
    return result


def mount(source: str | None, target: str, kind: str | None = None, flags: int = 0, options: str = "") -> None:
    texts = [None if text is None else text.encode() for text in (source, target, kind)]
    _check(libc.mount(*texts, ctypes.c_ulong(flags), options.encode() or None), f"mount {target}")


def prctl(option: int, value: int | bytes) -> None:
    value = value if isinstance(value, bytes) else ctypes.c_ulong(value)
    _check(libc.prctl(option, value, *[ctypes.c_ulong(0)] * 3), f"prctl {option}")


def forbid_new_ports() -> None:
    """From now on this process and its children cannot listen on any TCP port. Needs Linux 6.7."""

    class Rules(ctypes.Structure):
        _fields_ = [("files", ctypes.c_uint64), ("network", ctypes.c_uint64)]

    rules = Rules(0, LANDLOCK_ACCESS_NET_BIND_TCP)
    size = ctypes.c_size_t(ctypes.sizeof(rules))
    fd = _check(
        libc.syscall(SYS_LANDLOCK_CREATE_RULESET, ctypes.byref(rules), size, ctypes.c_uint32(0)), "landlock rules"
    )
    try:
        _check(libc.syscall(SYS_LANDLOCK_RESTRICT_SELF, fd, ctypes.c_uint32(0)), "landlock")
    finally:
        os.close(fd)
