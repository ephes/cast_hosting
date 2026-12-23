"""Settings for sites with django-cast. This package does not import it, the names are all it knows.

    from guestcache.presets import DJANGO_CAST

    GUESTCACHE = {**DJANGO_CAST, "ENABLED": True}

django-cast keeps feeds for five minutes on its own. That would hand an outdated feed to this cache, which
then holds it until the next change. Its feed cache has to be off while this one is on:

    CACHES["feeds"] = {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}
    CACHE_MIDDLEWARE_ALIAS = "feeds"

A comment form holds the time when it was rendered. It has to live longer than a page in the cache plus the
time somebody reads it (the default is two hours):

    COMMENTS_TIMEOUT = 24 * 60 * 60
"""

_COMMENT_OF_ROW = "(SELECT object_pk FROM django_comments WHERE id = {row}.comment_ptr_id)"

DJANGO_CAST = {
    # Not the API: its answers depend on the Accept header.
    "VIEWS": {
        "cast:feed_detail",
        "cast:latest_entries_feed",
        "cast:latest_entries_atom_feed",
        "cast:podcast_feed_rss",
        "cast:podcast_feed_atom",
        "cast:episode-transcript",
        "cast:twitter-player",
        "cast:chapters-json",
        "cast:podlove-transcript-json",
        "cast:podcastindex-transcript-json",
        "cast:webvtt-transcript",
    },
    # Not "theme": only pages in the theme of the site are kept.
    "PARAMS": {"date_after", "date_before", "date_facets", "category_facets", "tag_facets", "o", "episode_id"},
    "EMPTY_PARAMS": {"awaiting_approval", "next"},
    # The list of episodes loads its next page with htmx.
    "HEADERS": {"HTTP_HX_REQUEST": {"true"}, "HTTP_HX_TARGET": {"paging-area"}},
    "IGNORED_HEADERS": {
        *("HTTP_HX_CURRENT_URL", "HTTP_HX_TRIGGER", "HTTP_HX_TRIGGER_NAME", "HTTP_HX_BOOSTED"),
        "HTTP_HX_HISTORY_RESTORE_REQUEST",
    },
    "IGNORED_TABLES": {
        *("cast_spamfilter", "cast_voxhelmsettings", "cast_transcriptgeneration", "cast_transcriptglossaryterm"),
        "cast_contributorvoicereference",
        # Written by visitors.
        *("cast_newsletterdelivery", "cast_newsletterissue", "cast_newslettersubscriber", "django_comment_flags"),
    },
    "PAGE_TABLES": {
        "django_comments": "{row}.object_pk",
        "threadedcomments_comment": _COMMENT_OF_ROW,
        "cast_comments_commentauthormeta": (
            "(SELECT object_pk FROM django_comments WHERE CAST(id AS TEXT) = {row}.comment_pk)"
        ),
    },
}
