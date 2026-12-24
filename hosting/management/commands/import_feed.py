import json
import signal
import sys
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from hosting.feed_import import ImportFailed, import_feed, only_one_import


class Command(BaseCommand):
    help = (
        "Take over a podcast from the feed of its old host, with audio, cover, chapters, transcripts and people. "
        "Safe to run again: what is already there stays as it is; missing episodes, chapters, transcripts "
        "and people are added."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("url", help="Address of the RSS feed.")
        parser.add_argument("--limit", type=int, help="Only this many of the newest episodes.")
        parser.add_argument("--dry-run", action="store_true", help="Only read the feed and say what would happen.")
        parser.add_argument("--progress-json", action="store_true", help="Print one line of JSON for every step.")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["limit"] is not None and options["limit"] < 1:
            raise CommandError("--limit must be at least 1.")
        self.as_json = options["progress_json"]
        self.step = "feed"
        # A stop from outside becomes an exception, so that the temporary file goes.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        try:
            with only_one_import():
                import_feed(options["url"], self.report, limit=options["limit"], dry_run=options["dry_run"])
        except ImportFailed as error:
            raise CommandError(str(error)) from error
        except Exception:
            self.report(self.step, "failed", "An unexpected error stopped the import.")
            raise

    def report(
        self, name: str, state: str, message: str = "", current: int | None = None, total: int | None = None
    ) -> None:
        self.step = name
        if self.as_json:
            step = {"name": name, "state": state, "message": message, "current": current, "total": total}
            line = json.dumps(step)
        else:
            count = f" {current}/{total}" if total else ""
            line = f"{name}{count}: {message or state}"
        self.stdout.write(line)
        self.stdout.flush()
