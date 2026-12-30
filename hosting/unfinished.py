"""Where a process keeps its temporary files, above all uploads until they are complete.

Not in ``/tmp``: that is often in memory, and there a large upload counts for the memory limit of the site and ends it.
"""

import fcntl
import logging
import os
import shutil
import tempfile
from pathlib import Path

from hosting.package_format import work_directory

logger = logging.getLogger(__name__)


def keep_on_the_disk() -> None:
    """Give this process a directory of its own below ``DATA_DIR/tmp``, and remove what killed ones have left.

    A finished upload is moved from there to the media and not copied. Django and ``tempfile`` both follow.
    """
    try:
        tempfile.tempdir = own_directory()
    except OSError:  # a full disk, for example: visitors get their pages anyway
        logger.exception("Uploads go to the temporary directory of the system")


def own_directory() -> str:
    """Locked until the process ends, however it ends: so others can tell that nobody needs it any more."""
    place = work_directory("unfinished")
    place.mkdir(mode=0o700, exist_ok=True)
    everybody = os.open(place, os.O_RDONLY)
    try:
        fcntl.flock(everybody, fcntl.LOCK_EX)  # nobody shall find a new directory before it has its lock
        for old in place.iterdir():
            try:
                remove_if_unused(old)
            except BlockingIOError:  # its process is still at work
                pass
            except OSError:
                logger.exception("What an earlier process has left cannot be removed")
        mine = tempfile.mkdtemp(dir=place)
        fcntl.flock(os.open(mine, os.O_RDONLY), fcntl.LOCK_EX)  # stays open
    finally:
        os.close(everybody)
    return mine


def remove_if_unused(directory: Path) -> None:
    lock = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        shutil.rmtree(directory)
    finally:
        os.close(lock)
