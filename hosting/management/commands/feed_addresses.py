import json
from typing import Any

from cast.models import Blog
from cast.site_lookup import get_site_specific_unrestricted_page_or_404
from cast.views.feed import get_podcast_feed_urls
from django.conf import settings
from django.core.management.base import BaseCommand
from django.http import Http404
from django.urls import reverse
from wagtail.coreutils import get_dummy_request
from wagtail.models import Site

from hosting.models import SiteAccess


class Command(BaseCommand):
    help = "Print the addresses of all feeds that everybody can read, as one line of JSON. See docs/deployment.md."

    def handle(self, *args: Any, **options: Any) -> None:
        request = get_dummy_request(site=Site.objects.get(is_default_site=True))
        shows = []
        pages = Blog.objects.none() if SiteAccess.current().private else Blog.objects.live().order_by("path")
        for page in pages:
            try:
                show = get_site_specific_unrestricted_page_or_404(Blog, request, slug=page.slug).specific
            except Http404:  # what the feeds say too
                continue
            if show.is_podcast:
                feeds = [feed[kind] for feed in get_podcast_feed_urls(show) for kind in ("rss_url", "atom_url")]
            else:
                names = ("latest_entries_feed", "latest_entries_atom_feed")
                feeds = [reverse(f"cast:{name}", kwargs={"slug": show.slug}) for name in names]
            shows.append(
                {
                    "title": show.title,
                    "kind": "podcast" if show.is_podcast else "blog",
                    "feeds": [f"{settings.SITE_URL}{feed}" for feed in feeds],
                }
            )
        self.stdout.write(json.dumps(shows))
