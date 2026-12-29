from argparse import ArgumentParser
from typing import Any

from hosting.package_command import PackageCommand
from hosting.site_import import check_package, import_site


class Command(PackageCommand):
    help = "Put a package of export_site into a new site. Described in docs/site-package.md."
    done = "imported"
    work = staticmethod(import_site)

    def add_arguments(self, parser: ArgumentParser) -> None:
        super().add_arguments(parser)
        parser.add_argument("--check", action="store_true", help="Only say whether it can work, and write nothing.")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["check"]:
            self.work, self.done = check_package, "checked"
        super().handle(*args, **options)
