"""Fetch and read podcast feeds of strangers. See README.md."""

from .feed import Chapter, Episode, Feed, Person, Transcript, parse_chapters, parse_feed, read_chapters, read_feed
from .fetch import Download, FeedError, download

__all__ = [
    "Chapter",
    "Download",
    "Episode",
    "Feed",
    "FeedError",
    "Person",
    "Transcript",
    "download",
    "parse_chapters",
    "parse_feed",
    "read_chapters",
    "read_feed",
]
