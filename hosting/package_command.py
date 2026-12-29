"""What ``export_site`` and ``import_site`` have in common: progress, result and errors for the hosting agent."""

import errno
import json
import signal
import sys
import time
from argparse import ArgumentParser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from .package_format import PackageError, in_both_languages


class PackageCommand(BaseCommand):
    done: str  # key of the sentence for a success
    work: Callable[..., list[dict[str, str]]]

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("package", type=Path, help="Path of the package.")
        parser.add_argument("--progress-json", action="store_true", help="Print one line of JSON for every step.")
        parser.add_argument(
            "--full-speed",
            action="store_true",
            help="Do not spare the disk and use its last free space, on a machine without other sites.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        self.as_json = options["progress_json"]
        self.last = ("", 0.0)
        # A stop from outside becomes an exception, so that everything is cleaned up.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            notes = self.work(options["package"], self.progress, full_speed=options["full_speed"])
        except PackageError as error:
            self.fail(error.code, **error.values)
            raise CommandError(str(error)) from error
        except OSError as error:
            if error.errno not in {errno.ENOSPC, errno.EDQUOT}:
                self.fail("failed")
                raise
            self.fail("no_space")
            raise CommandError(str(PackageError("no_space", str(error)))) from error
        except Exception:
            self.fail("failed")
            raise
        self.result("ok", self.done, notes)

    def progress(self, name: str, current: int, total: int) -> None:
        """At most one line per second, and one for the end of every step."""
        state = "ok" if current == total else "running"
        now = time.monotonic()
        if state == "running" and self.last[0] == name and now < self.last[1] + 1:
            return
        self.last = (name, now)
        if self.as_json:
            self.line({"name": name, "state": state, "message": "", "current": current, "total": total})
        else:
            self.stdout.write(f"{name}: {current}/{total}")

    def fail(self, code: str, **values: object) -> None:
        if self.as_json:
            self.result("failed", code, [], **values)

    def result(self, state: str, code: str, notes: list[dict[str, str]], **values: object) -> None:
        texts = in_both_languages(code, **values)
        message = texts["de" if settings.LANGUAGE_CODE.startswith("de") else "en"]
        if self.as_json:
            step = {"name": "result", "state": state, "message": message, "current": None, "total": None}
            self.line(step | {"code": code, "texts": texts, "notes": notes})
        else:
            self.stdout.write("\n".join([texts["en"], *(note["en"] for note in notes)]))

    def line(self, step: dict[str, Any]) -> None:
        self.stdout.write(json.dumps(step))
        self.stdout.flush()
