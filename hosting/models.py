import hashlib
from datetime import timedelta
from typing import Any

from cast.models import Blog
from cast.models.repository import contexts
from cast.models.theme import get_template_base_dir
from django.conf import settings
from django.db import models
from django.http import HttpRequest
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.translation import gettext_lazy as _
from wagtail.admin.panels import FieldPanel
from wagtail.fields import RichTextField
from wagtail.models import Page, Site
from wagtail.search import index


class FooterPage(Page):
    """A page such as the legal notice. Once it is published, every page of the site links to it in its footer."""

    # Required, but only for publishing: an empty draft can wait for its text and never goes online by mistake.
    body = RichTextField(
        _("text of the page"),
        help_text=_(
            "Write the text of this page here and publish it. Until then nobody but you can see it, and after "
            "that its link is at the bottom of every page of your site. What a legal notice or a privacy policy has "
            "to say depends on your country and on what your site does; if in doubt, ask somebody who knows the law."
        ),
    )

    content_panels = [*Page.content_panels, FieldPanel("body")]
    search_fields = [*Page.search_fields, index.SearchField("body")]
    parent_page_types = ["cast.HomePage"]
    subpage_types: list[str] = []

    class Meta:
        verbose_name = _("page in the footer")
        verbose_name_plural = _("pages in the footer")

    def __str__(self) -> str:
        return self.title

    def get_context(self, request: HttpRequest, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """With the podcast, whose name and links the themes show at the top of every page."""
        blog = Blog.objects.live().first()
        theme = get_template_base_dir(request, blog.template_base_dir if blog else None)
        return super().get_context(request, *args, **kwargs) | {
            "blog": blog.specific if blog else None,
            "blog_url": blog.get_url(request) if blog else "",
            "root_nav_links": contexts.root_navigation(Site.find_for_request(request), request),
            "template_base_dir": theme,
            "theme_base": f"cast/{theme}/base.html",
        }

    def get_template(self, request: HttpRequest, *args: Any, **kwargs: Any) -> str:
        blog = Blog.objects.live().first()
        theme = get_template_base_dir(request, blog.template_base_dir if blog else None)
        return "hosting/footer_page_plain.html" if theme == "plain" else "hosting/footer_page.html"


class TranscriptJob(models.Model):
    """A job that Voxhelm got. It stays when its audio is deleted, because the limits of a day count it.

    A job whose answer got lost has the ``task_ref`` of its order as ``job_id`` until Voxhelm tells its own.
    """

    job_id = models.CharField(max_length=255, unique=True)
    started_at = models.DateTimeField(db_index=True)
    seconds = models.PositiveIntegerField()

    def __str__(self) -> str:
        return self.job_id


# WHO MAY SEE A PRIVATE SITE, see private_site.py
# ----------------------------------------------------------------------------
YEAR, WEEK, MONTH = timedelta(days=365), timedelta(days=7), timedelta(days=30)


def new_key() -> str:
    """Only letters and digits: a chat may cut other characters off the end of a link."""
    return get_random_string(32)


def hash_of(key: str) -> str:
    """No slow hash: nobody can guess a key, unlike a password."""
    return hashlib.sha256(key.encode()).hexdigest()


class SiteAccess(models.Model):
    """The switch of the site. There is one row at most, and none as long as nobody has touched it."""

    private = models.BooleanField(default=False)
    # Part of the link for the family. Readable, because it is shown again and again; it allows nothing but knocking.
    knock_key = models.CharField(max_length=32, default=new_key)

    class Meta:
        default_permissions = ("change",)
        verbose_name = _("private site")

    def __str__(self) -> str:
        return "private" if self.private else "public"

    @classmethod
    def current(cls) -> SiteAccess:
        return cls.objects.filter(pk=1).first() or cls(pk=1)

    @staticmethod
    def possible() -> bool:
        """Everybody can load the files in a bucket who knows their address."""
        return settings.MEDIA_STORAGE == "local"

    @classmethod
    def switch(cls, *, private: bool) -> None:
        cls.objects.update_or_create(pk=1, defaults={"private": private})


class Guest(models.Model):
    """Somebody who may see the private site."""

    name = models.CharField(max_length=40)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()

    def __str__(self) -> str:
        return self.name


class DeviceQuerySet(models.QuerySet):
    def waiting(self) -> DeviceQuerySet:
        return self.filter(guest=None, seen_at__gt=timezone.now() - MONTH)

    def let_in(self) -> DeviceQuerySet:
        return self.filter(guest__isnull=False, seen_at__gt=timezone.now() - YEAR)


class Device(models.Model):
    """One browser. Without a guest it has knocked and waits."""

    key_hash = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=40)  # as typed when knocking
    kind = models.CharField(max_length=40)  # such as "iPhone, Safari"
    guest = models.ForeignKey(Guest, null=True, on_delete=models.CASCADE, related_name="devices")
    created_at = models.DateTimeField(default=timezone.now)
    seen_at = models.DateTimeField(default=timezone.now)  # to the day

    objects = DeviceQuerySet.as_manager()

    class Meta:
        default_permissions = ()

    def __str__(self) -> str:
        return f"{self.name} ({self.kind})"


class GuestLink(models.Model):
    """A link that lets one browser in as this guest without knocking. Used, it is gone."""

    key_hash = models.CharField(max_length=64, unique=True)
    guest = models.OneToOneField(Guest, on_delete=models.CASCADE, related_name="link")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()

    def __str__(self) -> str:
        return str(self.guest)
