"""The finished pages, in the memory of one server process.

A page is in the store only as long as it is right: a reported change removes it, so what was unpublished,
deleted or moderated is gone from memory, too. Processes share nothing. Each one listens for itself, and a
restart, so also every deploy, begins with an empty store.
"""

import logging
import os
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass

from django.db import DEFAULT_DB_ALIAS

from .changes import Unavailable, changes_of
from .conf import config

logger = logging.getLogger("guestcache")

RETRY_SECONDS = 10  # between two attempts to reach the database
OVERHEAD = 1000  # bytes that Python needs for an entry besides its texts, roughly


@dataclass(frozen=True, slots=True)
class Entry:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes  # packed with gzip
    page: int | None  # id of the Wagtail page, for comments
    size: int


class Store:
    def __init__(self) -> None:
        self.ttl, self.max_bytes = config()["TTL"], config()["MAX_BYTES"]
        self.lock = threading.Lock()
        self.counts: Counter[str] = Counter()
        self.reported = time.monotonic()
        self._start()

    def _start(self) -> None:
        self.process = os.getpid()
        self.changes = None
        self.problem, self.retry = "", 0.0
        self.entries: OrderedDict[tuple, tuple[float, Entry]] = OrderedDict()
        self.size = 0
        self.generation = 0

    def look(self, key: tuple) -> tuple[Entry | None, int]:
        """The page if it is there and right, and the generation that ``keep`` wants back.

        Raises Unavailable if nobody can tell what is right.
        """
        with self.lock:
            self._refresh()
            expires, entry = self.entries.get(key, (0.0, None))
            if entry is not None and expires < time.monotonic():
                self._remove(key)
                entry = None
            if entry is not None:
                self.entries.move_to_end(key)
            return entry, self.generation

    def keep(self, key: tuple, entry: Entry, generation: int) -> None:
        """Keep a page, unless something changed since ``look`` returned this generation."""
        with self.lock:
            if generation != self.generation or entry.size > self.max_bytes // 8:
                return
            self._remove(key)
            self.entries[key] = time.monotonic() + self.ttl, entry
            self.size += entry.size
            while self.size > self.max_bytes:
                self._remove(next(iter(self.entries)))

    def _refresh(self) -> None:
        if self.process != os.getpid():
            # The server forked after its first request. Two processes must not use, nor close, one connection.
            self._of_parent = self.changes
            self._start()
        try:
            if time.monotonic() < self.retry:
                raise Unavailable
            if self.changes is None:
                self.changes = changes_of(DEFAULT_DB_ALIAS)
            changed = self.changes.read()
        except Unavailable as error:
            if str(error):
                self.retry = time.monotonic() + RETRY_SECONDS
                if str(error) != self.problem:
                    self.problem = str(error)
                    logger.warning("guestcache: pages are not cached: %s", error)
            self._clear()
            raise
        self.problem = ""
        if changed is None:
            self._clear()
        elif changed:
            for source in changed:
                self.counts[f"cleared by {source.partition(':')[0]}"] += 1
            pages = {report.removeprefix("page:") for report in changed if report.startswith("page:")}
            if len(pages) < len(changed):
                self._clear()
            else:
                self.generation += 1
                for key in [key for key, (_, entry) in self.entries.items() if str(entry.page) in pages]:
                    self._remove(key)

    def _clear(self) -> None:
        self.entries.clear()
        self.size = 0
        self.generation += 1

    def _remove(self, key: tuple) -> None:
        if (found := self.entries.pop(key, None)) is not None:
            self.size -= found[1].size

    def count(self, what: str) -> None:
        """For the log: how many answers came from the cache, and why others did not."""
        with self.lock:
            # Names of request headers are among them, and visitors can make up as many as they like.
            self.counts[what if what in self.counts or len(self.counts) < 100 else "other"] += 1
            interval, now = config()["REPORT_SECONDS"], time.monotonic()
            if not interval or now - self.reported < interval:
                return
            minutes, self.reported = (now - self.reported) / 60, now
            counts, self.counts = self.counts, Counter()
            pages, size = len(self.entries), self.size
        numbers = ", ".join(f"{name} {number}" for name, number in counts.most_common(30))
        logger.info("guestcache: %.0f min: %s; %d pages, %.1f MB", minutes, numbers, pages, size / 1e6)
