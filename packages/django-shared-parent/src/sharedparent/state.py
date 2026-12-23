"""16 bytes that the parent and one site share: when somebody needed the site last, and how many are there now.

It is the only thing a site can tell its parent besides ending.
"""

import fcntl
import os
import struct
import time

FORMAT = struct.Struct("=qq")
# Missing in the module fcntl of the Python that uv installs.
F_ADD_SEALS, F_SEAL_SEAL, F_SEAL_SHRINK, F_SEAL_GROW = 1033, 1, 2, 4


def create() -> int:
    fd = os.memfd_create("state", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    write(fd, time.monotonic_ns(), 1)  # the visitor who wakes the site: nobody may take its place before
    # A site cannot make it larger and so fill the memory outside of its own limit.
    fcntl.fcntl(fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL)
    return fd


def write(fd: int, last: int, connections: int) -> None:
    os.pwrite(fd, FORMAT.pack(last, connections), 0)


def read(fd: int) -> tuple[int, int]:
    return FORMAT.unpack(os.pread(fd, FORMAT.size, 0))
