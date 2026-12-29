from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand

from hosting.package_format import PackageError, one_at_a_time
from hosting.transcripts import Run


class Command(BaseCommand):
    help = "Go on with the transcripts that were ordered in the CMS, and end. docs/deployment.md says when to call it."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--no-new",
            action="store_true",
            help="Only look after the running one, for a limit of the server.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            with one_at_a_time("transcripts.lock"):
                Run(may_start=not options["no_new"])()
        except PackageError:  # an earlier run is still uploading
            self.stdout.write("Another run is still at work.")
