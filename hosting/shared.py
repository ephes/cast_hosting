"""This project under ``packages/django-shared-parent``: many sites from one warm parent process."""

from cast.models import Blog, Episode, Podcast, Post
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import translation

from hosting.threads import fill_registers
from hosting.unfinished import keep_on_the_disk

# What an instance chooses for itself, see docs/deployment.md. A site that differs in anything else, for example
# in the kind of its database or media storage, needs a process of its own.
MAY_DIFFER = {
    "SECRET_KEY",
    "PDCST_LOGIN_PUBLIC_KEY",
    "PDCST_SITE_ID",
    "ACCOUNT_URL",
    "LANGUAGE_CODE",
    "TIME_ZONE",
    "STORAGES",  # keys and folder in S3; MEDIA_STORAGE has to be the same, because it decides about an address
    # access to Voxhelm and its limits
    *("CAST_VOXHELM_API_BASE", "CAST_VOXHELM_API_KEY", "CAST_VOXHELM_MODEL", "CAST_VOXHELM_LANGUAGE"),
    *("CAST_VOXHELM_DIARIZATION_ENABLED", "CAST_VOXHELM_PRIORITY", "CAST_VOXHELM_POLL_TIMEOUT"),
    *("TRANSCRIPTS_PER_DAY", "TRANSCRIPT_HOURS_PER_DAY", "TRANSCRIPT_MAX_HOURS"),
    # access to Mediahelm; the last one follows from the other two
    *("CAST_MEDIAHELM_API_BASE", "CAST_MEDIAHELM_API_KEY", "CAST_RENDITION_TASK_BACKEND"),
    # from SITE_URL
    *("SITE_URL", "ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS", "WAGTAILADMIN_BASE_URL", "WAGTAIL_SITE_NAME"),
    *("DEFAULT_FROM_EMAIL", "SERVER_EMAIL"),
    # from EMAIL_URL
    *("EMAIL_BACKEND", "EMAIL_FILE_PATH", "EMAIL_HOST", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "EMAIL_PORT"),
    *("EMAIL_USE_TLS", "EMAIL_USE_SSL", "WAGTAIL_PASSWORD_RESET_ENABLED"),
}


def begin() -> None:
    keep_on_the_disk()


def warm_up(client: Client) -> None:
    """Open every kind of page once, as a guest and as the editor, in both languages."""
    fill_registers()
    podcast = Podcast.objects.first()
    show, kind = (podcast, Episode) if podcast else (Blog.objects.get(), Post)
    page = kind(title="Episode", slug="episode", body=[("overview", [("paragraph", "<p>Text</p>")])])
    show.add_child(instance=page)
    guest = [
        *("/", "/health/", "/nothing-here/", show.url, page.url),
        reverse("cast:latest_entries_feed", kwargs={"slug": show.slug}),
        reverse("wagtailadmin_login"),
    ]
    if podcast:
        guest += [
            reverse(f"cast:podcast_feed_{format}", kwargs={"slug": show.slug, "audio_format": "mp3"})
            for format in ("rss", "atom")
        ]
    editor = [
        reverse("wagtailadmin_home"),
        reverse("wagtailadmin_explore", args=[show.pk]),
        reverse("wagtailadmin_pages:edit", args=[show.pk]),
        reverse("wagtailadmin_pages:edit", args=[page.pk]),
        reverse("wagtailadmin_pages:add", args=["cast", kind._meta.model_name, show.pk]),
        reverse("castaudio:index"),
        reverse("castaudio:add"),
        reverse("wagtailimages:index"),
        reverse("wagtailimages:add_multiple"),
        reverse("wagtailusers_users:index"),
        reverse("private_site"),
    ]
    for language in ("de", "en"):
        with translation.override(language):
            for address in guest:
                client.get(address, secure=True)
    client.force_login(get_user_model().objects.get())
    for language in ("de", "en"):
        with translation.override(language):
            for address in editor:
                client.get(address, secure=True)
