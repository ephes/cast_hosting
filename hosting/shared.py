"""This project under ``packages/django-shared-parent``: many sites from one warm parent process."""

from cast.models import Episode, Podcast
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import translation

from hosting.threads import fill_registers

# What an instance chooses for itself, see docs/deployment.md. A site that differs in anything else, for example
# in the kind of its database or media storage, needs a process of its own.
MAY_DIFFER = {
    "SECRET_KEY",
    "PDCST_LOGIN_PUBLIC_KEY",
    "LANGUAGE_CODE",
    "TIME_ZONE",
    "STORAGES",  # keys and folder in S3; MEDIA_STORAGE has to be the same, because it decides about an address
    # from SITE_URL
    *("SITE_URL", "ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS", "WAGTAILADMIN_BASE_URL", "WAGTAIL_SITE_NAME"),
    *("DEFAULT_FROM_EMAIL", "SERVER_EMAIL"),
    # from EMAIL_URL
    *("EMAIL_BACKEND", "EMAIL_FILE_PATH", "EMAIL_HOST", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "EMAIL_PORT"),
    *("EMAIL_USE_TLS", "EMAIL_USE_SSL", "WAGTAIL_PASSWORD_RESET_ENABLED"),
}


def warm_up(client: Client) -> None:
    """Open every kind of page once, as a guest and as the editor, in both languages."""
    fill_registers()
    podcast = Podcast.objects.get()
    episode = Episode(title="Episode", slug="episode", body=[("overview", [("paragraph", "<p>Text</p>")])])
    podcast.add_child(instance=episode)
    guest = [
        *("/", "/health/", "/nothing-here/", podcast.url, episode.url),
        reverse("cast:latest_entries_feed", kwargs={"slug": podcast.slug}),
        reverse("cast:podcast_feed_rss", kwargs={"slug": podcast.slug, "audio_format": "mp3"}),
        reverse("cast:podcast_feed_atom", kwargs={"slug": podcast.slug, "audio_format": "mp3"}),
        reverse("wagtailadmin_login"),
    ]
    editor = [
        reverse("wagtailadmin_home"),
        reverse("wagtailadmin_explore", args=[podcast.pk]),
        reverse("wagtailadmin_pages:edit", args=[podcast.pk]),
        reverse("wagtailadmin_pages:edit", args=[episode.pk]),
        reverse("wagtailadmin_pages:add", args=["cast", "episode", podcast.pk]),
        reverse("castaudio:index"),
        reverse("castaudio:add"),
        reverse("wagtailimages:index"),
        reverse("wagtailimages:add_multiple"),
        reverse("wagtailusers_users:index"),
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
