"""Read the parts of an RSS podcast feed that a move to another host needs."""

import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree

from .fetch import FeedError, download

FEED_MAX_BYTES = 20 * 1024 * 1024
FEED_SECONDS = 60
MAX_TAGS = 1_000_000  # an element takes much more memory than its text

PREFIXES = {  # in lower case and without a slash at the end, because feeds differ in both
    "": "",
    "http://www.itunes.com/dtds/podcast-1.0.dtd": "itunes:",
    "http://purl.org/rss/1.0/modules/content": "content:",
    "https://podcastindex.org/namespace/1.0": "podcast:",
    "https://github.com/podcastindex-org/podcast-namespace/blob/main/docs/1.0.md": "podcast:",
    "http://podlove.org/simple-chapters": "psc:",
}
AUDIO_SUFFIXES = {".mp3", ".m4a", ".oga", ".ogg", ".opus"}
EXPLICIT = {"yes": "yes", "true": "yes", "explicit": "yes", "no": "no", "false": "no", "clean": "clean"}
EXTRAS = {
    "podcast:chapters": "chapters",
    "psc:chapters": "chapters",
    "podcast:transcript": "transcripts",
    "podcast:person": "people",
}
DURATION = re.compile(r"(?:(?:(\d{1,4}):)?(\d{1,4}):)?(\d{1,7})(?:\.\d*)?", re.ASCII)


@dataclass(frozen=True)
class Episode:
    """One item of a feed. A text is empty and a number is None if the feed does not say it."""

    guid: str  # without a GUID the address of the audio, which apps use as well
    title: str
    published_at: datetime | None
    notes: str  # HTML of a stranger: clean it before showing it
    audio_url: str  # empty if there is no audio, for example in a video episode
    audio_size: int | None
    duration: int | None  # seconds
    season: int | None
    number: int | None
    type: str  # "full", "trailer", "bonus" or ""
    explicit: str  # "yes", "no", "clean" or ""
    extras: frozenset[str]  # which of "chapters", "transcripts" and "people" it has


@dataclass(frozen=True)
class Feed:
    title: str
    subtitle: str
    description: str  # HTML of a stranger: clean it before showing it
    language: str
    link: str
    author: str
    email: str
    image_url: str
    categories: dict[str, list[str]]  # subcategories by category
    type: str  # "episodic", "serial" or ""
    explicit: str  # "yes", "no", "clean" or ""
    episodes: tuple[Episode, ...]  # newest first


def read_feed(url: str) -> Feed:
    """Fetch a feed from a public address and read it, or raise a FeedError."""
    content = io.BytesIO()
    result = download(url, content, max_bytes=FEED_MAX_BYTES, seconds=FEED_SECONDS)
    return parse_feed(content.getvalue(), result.url)


def parse_feed(xml: bytes, url: str = "") -> Feed:
    """Read a feed. ``url`` is its own address, for relative addresses in it."""
    not_a_feed = FeedError("not_a_feed", "There is no podcast feed (RSS) at this address.")
    if xml.count(b"<") > MAX_TAGS:
        raise FeedError("too_large", "The feed has too many elements.")
    try:
        # Some blogs send empty lines before the XML declaration.
        root = ElementTree.fromstring(xml.lstrip(), forbid_dtd=True)
    except (ParseError, ValueError, LookupError) as problem:  # ValueError: a DTD, see defusedxml
        raise not_a_feed from problem
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise not_a_feed

    fields = _Fields(channel)
    owner = _Fields(fields.first("itunes:owner"))
    image = fields.attribute("itunes:image", "href") or _Fields(fields.first("image")).text("url")
    episodes = [_episode(_Fields(item), url) for item in fields.all("item")]
    oldest = datetime.min.replace(tzinfo=UTC)
    return Feed(
        title=fields.line("title") or fields.line("itunes:title"),
        subtitle=fields.line("itunes:subtitle"),
        description=fields.text("description") or fields.text("itunes:summary"),
        language=fields.line("language"),
        link=_absolute(url, fields.text("link")),
        author=fields.line("itunes:author") or owner.line("itunes:name"),
        email=owner.line("itunes:email"),
        image_url=_absolute(url, image),
        categories=_categories(fields),
        type=_one_of(fields.line("itunes:type"), {"episodic", "serial"}),
        explicit=EXPLICIT.get(fields.line("itunes:explicit").lower(), ""),
        episodes=tuple(sorted(episodes, key=lambda episode: episode.published_at or oldest, reverse=True)),
    )


class _Fields:
    """The children of an element by name, with one spelling per namespace."""

    def __init__(self, element: Element | None) -> None:
        self._children: dict[str, list[Element]] = {}
        for child in () if element is None else element:
            if isinstance(child.tag, str):
                namespace, _, name = child.tag.rpartition("}")
                prefix = PREFIXES.get(namespace.strip("{/").lower(), "?")
                self._children.setdefault(prefix + name, []).append(child)

    def __contains__(self, name: str) -> bool:
        return name in self._children

    def all(self, name: str) -> list[Element]:
        return self._children.get(name, [])

    def first(self, name: str) -> Element | None:
        return next(iter(self.all(name)), None)

    def text(self, name: str) -> str:
        element = self.first(name)
        return "" if element is None else "".join(element.itertext()).strip()

    def line(self, name: str) -> str:
        return re.sub(r"[ \t\r\n]+", " ", self.text(name))

    def attribute(self, name: str, key: str) -> str:
        element = self.first(name)
        return "" if element is None else element.get(key, "").strip()


def _episode(fields: _Fields, url: str) -> Episode:
    enclosures = ((_absolute(url, item.get("url", "")), item) for item in fields.all("enclosure"))
    audio_url, audio = next((found for found in enclosures if _is_audio(*found)), ("", None))
    return Episode(
        guid=fields.text("guid") or audio_url,
        title=fields.line("title") or fields.line("itunes:title"),
        published_at=_date(fields.text("pubDate")),
        notes=fields.text("content:encoded") or fields.text("description") or fields.text("itunes:summary"),
        audio_url=audio_url,
        audio_size=None if audio is None else _number(audio.get("length", "")),
        duration=_duration(fields.text("itunes:duration")),
        season=_number(fields.text("itunes:season") or fields.text("podcast:season")),
        number=_number(fields.text("itunes:episode") or fields.text("podcast:episode")),
        type=_one_of(fields.line("itunes:episodeType"), {"full", "trailer", "bonus"}),
        explicit=EXPLICIT.get(fields.line("itunes:explicit").lower(), ""),
        extras=frozenset(extra for name, extra in EXTRAS.items() if name in fields),
    )


def _is_audio(url: str, enclosure: Element) -> bool:
    by_type = enclosure.get("type", "").strip().lower().startswith("audio/")
    return bool(url) and (by_type or PurePosixPath(urlsplit(url).path).suffix.lower() in AUDIO_SUFFIXES)


def _absolute(base: str, address: str) -> str:
    """The complete http(s) address, or an empty text if there is none."""
    try:
        url = urljoin(base, address.strip()) if address.strip() else ""
        parts = urlsplit(url)
        return url if parts.scheme in {"http", "https"} and parts.hostname and parts.port != 0 else ""
    except ValueError:  # also from a port that is no number
        return ""


def _categories(fields: _Fields) -> dict[str, list[str]]:
    categories: dict[str, list[str]] = {}
    for element in fields.all("itunes:category"):
        if name := element.get("text", "").strip():
            categories.setdefault(name, []).extend(_names(_Fields(element).all("itunes:category")))
    return categories


def _names(elements: list[Element]) -> Iterator[str]:
    return (name for element in elements if (name := element.get("text", "").strip()))


def _one_of(value: str, known: set[str]) -> str:
    return value.lower() if value.lower() in known else ""


def _number(text: str) -> int | None:
    """A positive number that every database can store."""
    text = text.strip()
    return int(text) or None if re.fullmatch(r"\d{1,9}", text, re.ASCII) else None


def _duration(text: str) -> int | None:
    match = DURATION.fullmatch(text)
    if match is None:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds or None


def _date(text: str) -> datetime | None:
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            date = parse(text)
            return (date if date.tzinfo else date.replace(tzinfo=UTC)).astimezone(UTC)
        except (ValueError, OverflowError):
            continue
    return None
