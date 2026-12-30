from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from hosting.models import Device, Guest, GuestLink, SiteAccess, new_key


class Command(BaseCommand):
    help = (
        "After a restore and before the site answers again: close a private site and forget who was let in, because "
        "the copy knows nothing of what changed since. See docs/deployment.md."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--private",
            action="store_true",
            help="The site was private at last. Without it a site that never was in this copy stays open.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            # The row of the switch is there as soon as somebody has touched it.
            if not (options["private"] or SiteAccess.objects.exists()):
                self.stdout.write("This site was never private, nothing changed.")
                return
            links, _ = GuestLink.objects.all().delete()
            devices, _ = Device.objects.all().delete()
            SiteAccess.objects.update_or_create(pk=1, defaults={"private": True, "knock_key": new_key()})
            people = Guest.objects.count()
        self.stdout.write("The site is closed, and the link for the family is a new one.")
        counted = {"Devices removed": devices, "Personal links removed": links, "People kept as names": people}
        self.stdout.write(". ".join(f"{what}: {count}" for what, count in counted.items()) + ".")
