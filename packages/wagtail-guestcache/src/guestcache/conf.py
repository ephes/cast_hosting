"""The setting ``GUESTCACHE``. Sets and dictionaries extend the defaults below, other values replace them.

Everything here is a list of what is known to be harmless. What nobody listed is not cached, or empties
the cache once too often: a forgotten entry makes the site slower, never wrong.

A name that ends in ``*`` stands for all names with this beginning.
"""

from collections.abc import Iterable
from functools import cache
from typing import Any

from django.conf import settings

DEFAULTS: dict[str, Any] = {
    "ENABLED": True,
    # A page is thrown away after this time even if nothing changed, because it may show times or files of a storage.
    "TTL": 4 * 60 * 60,
    # Memory of each server process for its pages.
    "MAX_BYTES": 32 * 1024 * 1024,
    # Every so many seconds each process logs how many answers came from the cache; 0 for never.
    "REPORT_SECONDS": 15 * 60,
    # Names of the views whose answer is the same for every guest. Wagtail serves all pages through one.
    "VIEWS": {"wagtail_serve"},
    # Query parameters that these views know.
    "PARAMS": {"page"},
    # Free text, too varied and too personal to keep. Listed only because an empty one changes nothing.
    "EMPTY_PARAMS": {"q", "query", "search"},
    # What others append to our links. It is removed before the page renders.
    "IGNORED_PARAMS": {
        *("", "amp", "amp;*", "ref", "trk", "utm_*", "mtm_*", "pk_*"),
        *("fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "msclkid"),
    },
    "IGNORED_COOKIES": {settings.CSRF_COOKIE_NAME},
    # Request headers that change the page, with the values worth keeping: {"HTTP_HX_REQUEST": {"true"}}.
    "HEADERS": {},
    # Request headers that do not change the page. It never gets to see them.
    "IGNORED_HEADERS": {
        *("HTTP_ACCEPT", "HTTP_ACCEPT_*", "HTTP_USER_AGENT", "HTTP_REFERER", "HTTP_FROM", "HTTP_ORIGIN"),
        *("HTTP_CACHE_CONTROL", "HTTP_PRAGMA", "HTTP_IF_*", "HTTP_RANGE", "HTTP_A_IM", "HTTP_ICY_METADATA"),
        *("HTTP_SEC_*", "HTTP_DNT", "HTTP_SAVE_DATA", "HTTP_PURPOSE", "HTTP_X_PURPOSE", "HTTP_X_MOZ"),
        *("HTTP_CONNECTION", "HTTP_KEEP_ALIVE", "HTTP_TE", "HTTP_PRIORITY", "HTTP_UPGRADE", "HTTP_HTTP2_SETTINGS"),
        *("HTTP_UPGRADE_INSECURE_REQUESTS", "HTTP_VIA", "HTTP_FORWARDED", "HTTP_X_FORWARDED_*", "HTTP_X_REAL_IP"),
        *("HTTP_X_REQUEST_ID", "HTTP_TRACEPARENT", "HTTP_TRACESTATE", "HTTP_BAGGAGE", "HTTP_SENTRY_TRACE"),
        *("HTTP_CDN_LOOP", "HTTP_CF_*", "HTTP_X_PLAYBACK_SESSION_ID", settings.CSRF_HEADER_NAME),
    },
    # Tables that the site writes in normal operation and that no page shows.
    "IGNORED_TABLES": {
        *("guestcache_*", "django_migrations", "django_session", "django_admin_log", "django_tasks*"),
        *("account_*", "socialaccount_*", "authtoken_*", "wagtailcore_apitoken"),
        *("wagtailcore_revision", "wagtailcore_modellogentry", "wagtailcore_pagelogentry"),
        *("wagtailcore_referenceindex", "wagtailcore_comment", "wagtailcore_commentreply"),
        *("wagtailcore_pagesubscription", "wagtailcore_taskstate", "wagtailcore_workflowstate"),
        *("wagtailcore_uploadedfile", "wagtailadmin_*", "wagtailusers_*", "wagtailsearch_*"),
        "wagtailsearchpromotions_*",
        # Written by visitors, who must not be able to empty the cache.
        "wagtailforms_*",
    },
    # A new row is created while a page renders, and only that page shows it. Changed and removed rows count.
    "IGNORED_INSERTS": {"wagtailimages_rendition", "wagtailembeds_embed"},
    "IGNORED_COLUMNS": {
        "wagtailcore_page": {
            *("latest_revision_id", "latest_revision_created_at", "live_revision_id", "has_unpublished_changes"),
            *("draft_title", "locked", "locked_at", "locked_by_id", "go_live_at", "expire_at", "numchild"),
        },
    },
    # Tables whose rows belong to one page, as an SQL expression for its id ({row} is NEW or OLD). A change
    # throws away only that page. For what visitors write, such as comments.
    "PAGE_TABLES": {},
}


def merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """``extra`` on top of ``base``; sets and dictionaries grow instead of being replaced."""
    if unknown := extra.keys() - DEFAULTS.keys():
        raise ValueError(f"Unknown GUESTCACHE settings: {', '.join(sorted(unknown))}")
    merged = dict(base)
    for name, value in extra.items():
        merged[name] = base[name] | value if isinstance(DEFAULTS[name], (set, dict)) and name in base else value
    return merged


@cache
def config() -> dict[str, Any]:
    return merge(DEFAULTS, getattr(settings, "GUESTCACHE", {}))


class Names:
    """Names to look something up in, where ``utm_*`` stands for everything that begins with ``utm_``."""

    def __init__(self, names: Iterable[str]) -> None:
        self.whole = frozenset(name for name in names if not name.endswith("*"))
        self.beginnings = tuple(name[:-1] for name in names if name.endswith("*"))

    def __contains__(self, name: str) -> bool:
        return name in self.whole or name.startswith(self.beginnings)
