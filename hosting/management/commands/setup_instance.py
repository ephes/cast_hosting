import sys
from argparse import ArgumentParser
from typing import Any
from urllib.parse import urlsplit

from cast.models import Blog, HomePage, Podcast, TemplateBaseDirectory, get_template_base_dir_choices
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.password_validation import validate_password
from django.contrib.sites.models import Site as DjangoSite
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse
from django.utils.text import slugify
from django.utils.translation import gettext
from wagtail.coreutils import get_supported_content_language_variant
from wagtail.models import Locale, Page, Site

from hosting.models import FooterPage

PODCAST_SLUG = "show"
NOT_EXPLICIT = 2  # django-cast starts with yes


def follow_environment() -> None:
    """Copy SITE_URL to the two site tables, from which full links are built, and the language to the pages."""
    address = urlsplit(settings.SITE_URL)
    site = Site.objects.get(is_default_site=True)
    site.hostname = address.hostname
    site.port = address.port or (443 if address.scheme == "https" else 80)
    site.save()
    DjangoSite.objects.update_or_create(
        pk=settings.SITE_ID, defaults={"domain": address.netloc, "name": address.netloc[:50]}
    )
    # The instance has one language; pages belong to the locale, not to its code.
    Locale.objects.update(language_code=get_supported_content_language_variant(settings.LANGUAGE_CODE))


class Command(BaseCommand):
    help = (
        "Set up an empty instance: site address, podcast page, theme and editor account. "
        "Safe to run again: only the address and the language follow the environment."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--title", required=True, help="Title of the podcast.")
        parser.add_argument(
            "--theme",
            default="bootstrap5",
            choices=[slug for slug, _label in get_template_base_dir_choices()],
            help="Theme of the site (default: %(default)s).",
        )
        parser.add_argument("--username", required=True, help="Login name of the editor account.")
        parser.add_argument("--email", default="", help="Mail address of the editor account.")
        parser.add_argument(
            "--password-stdin",
            action="store_true",
            help="Read the password of the editor account from standard input. Without it the account has none.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        password = sys.stdin.readline().rstrip("\r\n") if options["password_stdin"] else None
        if password == "":
            raise CommandError("--password-stdin was given, but standard input is empty.")
        try:
            with transaction.atomic():
                editor = self.ensure_editor(options["username"], options["email"], password)
                show = self.ensure_podcast(options["title"], options["theme"], editor)
                follow_environment()
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from error

        if isinstance(show, Podcast):
            feed = reverse("cast:podcast_feed_rss", kwargs={"slug": show.slug, "audio_format": "mp3"})
        else:
            feed = reverse("cast:latest_entries_feed", kwargs={"slug": show.slug})
        self.stdout.write(f"Site: {settings.SITE_URL}/")
        self.stdout.write(f"Feed: {settings.SITE_URL}{feed}")
        self.stdout.write(f"CMS: {settings.SITE_URL}{reverse('wagtailadmin_home')}")

    def ensure_editor(self, username: str, email: str, password: str | None) -> AbstractUser | None:
        """Create the account of the customer, who owns the site and may do everything in it."""
        User = get_user_model()
        editor = User.objects.filter(username=username).first()
        if editor is None and User.objects.filter(is_superuser=True).exists():
            # The customer may have renamed the account; a second one would be a surprise.
            self.stdout.write(f"Another editor account is already there, not created: {username}")
            return None
        created = editor is None
        if created:
            editor = User(username=username, email=email, is_staff=True, is_superuser=True)
            editor.set_unusable_password()
            editor.full_clean()
        # After the first login the password, or having none, is the choice of the customer.
        sets_password = password is not None and not editor.has_usable_password() and editor.last_login is None
        if sets_password:
            validate_password(password, editor)
            editor.set_password(password)
        if created or sets_password:
            editor.save()
        self.stdout.write(f"Editor account {username}: {'created' if created else 'already there'}")
        if not editor.has_usable_password():
            self.stdout.write("The editor account has no password yet.")
        return editor

    def ensure_podcast(self, title: str, theme: str, editor: AbstractUser | None) -> Blog:
        """Replace Wagtail's welcome page by a start page that leads to the podcast. A deleted podcast comes anew,
        but a site that has only a blog, for example from a package, stays one."""
        podcast = Podcast.objects.first()
        if podcast is not None:
            if podcast.author is None and podcast.revisions.count() == 1:
                # Set up before there was an author, and never edited since.
                podcast.author = podcast.title
                podcast.latest_revision.content["author"] = podcast.author
                podcast.latest_revision.save(update_fields=["content"])
                podcast.save(update_fields=["author"])
            self.stdout.write(f"Podcast already there, not changed: {podcast.title}")
            return podcast
        if (blog := Blog.objects.first()) is not None:
            self.stdout.write(f"A site with a blog and no podcast, not changed: {blog.title}")
            return blog

        site = Site.objects.get(is_default_site=True)
        welcome_page = site.root_page
        start_page = welcome_page.specific
        was_deleted = isinstance(start_page, HomePage)
        if not was_deleted:
            start_page = HomePage(title=title, slug="start", owner=editor)
            Page.get_first_root_node().add_child(instance=start_page)
        podcast = Podcast(
            title=title,
            slug=PODCAST_SLUG,
            owner=editor,
            author=title,
            explicit=NOT_EXPLICIT,
            # Whoever wants comments answers for them, also in the privacy policy.
            comments_enabled=False,
        )
        start_page.add_child(instance=podcast)
        podcast.save_revision(user=editor).publish()
        if was_deleted:
            # Only the redirect: the start page may be offline or have a draft, and the theme is the customer's.
            HomePage.objects.filter(pk=start_page.pk).update(alias_for_page=podcast)
            self.stdout.write(f"Podcast created again: {title}")
            return podcast
        start_page.alias_for_page = podcast
        start_page.save_revision(user=editor).publish()
        for name in (gettext("Legal notice"), gettext("Privacy")):
            page = FooterPage(title=name, slug=slugify(name), owner=editor, live=False)
            start_page.add_child(instance=page)
            page.save_revision(user=editor, clean=False)  # the text is still missing

        site.root_page = start_page
        site.site_name = title
        site.save()
        TemplateBaseDirectory.objects.update_or_create(site=site, defaults={"name": theme})
        if welcome_page.specific_class is Page and welcome_page.is_leaf():
            welcome_page.delete()
        self.stdout.write(f"Podcast created: {title} (theme {theme}, language {settings.LANGUAGE_CODE})")
        return podcast
