from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from hosting.login import owner


class Command(BaseCommand):
    help = (
        "After a restore and before the site answers again: switch off every account but that of the owner, because "
        "the copy knows nothing of those that were removed since. See docs/deployment.md."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            keep = owner()
            # The passwords stay: without a usable one Django sends no mail for a new one. Row by row would call
            # signals of Wagtail; nothing else of the accounts changes.
            others = get_user_model().objects.filter(is_active=True).exclude(pk=keep.pk if keep else None)
            count = others.update(is_active=False)
        self.stdout.write(f"Accounts switched off: {count}. The owner can switch them on again in the CMS.")
        if keep is None:
            self.stderr.write("There is no active superuser, so nobody can sign in to this site.")
