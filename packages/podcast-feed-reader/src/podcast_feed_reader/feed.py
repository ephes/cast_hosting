"""Read the parts of an RSS podcast feed that a move to another host needs."""

import io
import json
import math
import re
from collections.abc import Iterable, Iterator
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
CHAPTERS_MAX_BYTES = 2 * 1024 * 1024
CHAPTERS_SECONDS = 30
MAX_CHAPTERS = 1000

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
HOSTS = {"", "host", "co-host", "cohost", "guest host"}  # without a role it is the host
DURATION = re.compile(r"(?:(?:(\d{1,4}):)?(\d{1,4}):)?(\d{1,7})(\.\d*)?", re.ASCII)


@dataclass(frozen=True)
class Chapter:
    start: float  # seconds
    title: str
    link: str


@dataclass(frozen=True)
class Transcript:
    url: str
    type: str  # media type in lower case, such as "text/vtt"

    @property
    def has_times(self) -> bool:
        """Only a text with times can go along with the audio."""
        return self.type not in {"text/html", "text/plain"}


@dataclass(frozen=True)
class Person:
    name: str
    role: str  # "host", "guest" or what else the feed says, in lower case
    link: str
    image_url: str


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
    chapters: tuple[Chapter, ...]  # those in the feed itself
    chapters_url: str  # a file with chapters, for read_chapters
    transcripts: tuple[Transcript, ...]  # the same text in several formats
    people: tuple[Person, ...]  # of the episode, otherwise those of the podcast

    @property
    def extras(self) -> frozenset[str]:
        """Which of "chapters", "transcripts" and "people" it has."""
        found = {
            "chapters": self.chapters or self.chapters_url,
            "transcripts": self.transcripts,
            "people": self.people,
        }
        return frozenset(name for name, values in found.items() if values)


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


def read_chapters(url: str) -> tuple[Chapter, ...]:
    """Fetch the chapters (podcast:chapters) of an episode, or raise a FeedError."""
    content = io.BytesIO()
    result = download(url, content, max_bytes=CHAPTERS_MAX_BYTES, seconds=CHAPTERS_SECONDS)
    return parse_chapters(content.getvalue(), result.url)


def parse_chapters(content: bytes, url: str = "") -> tuple[Chapter, ...]:
    """Read a JSON file with chapters. ``url`` is its own address, for relative addresses in it."""
    try:
        found = json.loads(content)["chapters"]
        # A chapter with "toc": false is not meant to be seen.
        entries = [entry for entry in found if entry.get("toc") is not False]
        if len(entries) > MAX_CHAPTERS:
            raise ValueError("too many chapters")
        chapters = [
            _chapter(_seconds(entry.get("startTime")), entry.get("title"), entry.get("url"), url) for entry in entries
        ]
        if entries and not any(chapters):
            raise ValueError("no usable chapter")
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as problem:
        raise FeedError("not_chapters", "The file with the chapters cannot be read.") from problem
    return _in_order(chapters)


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
    people = _people(fields, url)
    episodes = [_episode(_Fields(item), url, people) for item in fields.all("item")]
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


def _episode(fields: _Fields, url: str, regulars: tuple[Person, ...]) -> Episode:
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
        chapters=_in_order(
            _chapter(_start(chapter.get("start", "")), chapter.get("title"), chapter.get("href"), url)
            for chapter in _Fields(fields.first("psc:chapters")).all("psc:chapter")
        ),
        chapters_url=_absolute(url, fields.attribute("podcast:chapters", "url")),
        transcripts=tuple(
            Transcript(address, element.get("type", "").partition(";")[0].strip().lower())
            for element in fields.all("podcast:transcript")
            if (address := _absolute(url, element.get("url", "")))
        ),
        people=_people(fields, url) or regulars,
    )


def _people(fields: _Fields, url: str) -> tuple[Person, ...]:
    people = []
    for element in fields.all("podcast:person"):
        role = " ".join(element.get("role", "").lower().split())
        if name := " ".join("".join(element.itertext()).split()):
            image = _absolute(url, element.get("img", ""))
            people.append(
                Person(name, "host" if role in HOSTS else role, _absolute(url, element.get("href", "")), image)
            )
    return tuple(people)


def _chapter(start: float | None, title: object, link: object, url: str) -> Chapter | None:
    # JSON can hold characters that no database stores.
    title = (
        " ".join(title.replace("\0", "").encode(errors="ignore").decode().split()) if isinstance(title, str) else ""
    )
    if start is None or not title:
        return None
    return Chapter(start, title, _absolute(url, link) if isinstance(link, str) else "")


def _in_order(chapters: Iterable[Chapter | None]) -> tuple[Chapter, ...]:
    """Sorted, with one for each time, and none if somebody sends a flood of them."""
    by_start: dict[float, Chapter] = {}
    for chapter in chapters:
        if chapter is not None:
            by_start.setdefault(chapter.start, chapter)
    return tuple(by_start[start] for start in sorted(by_start)) if len(by_start) <= MAX_CHAPTERS else ()


def _start(text: str) -> float | None:
    match = DURATION.fullmatch(text.strip())
    if match is None:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups()[:3])
    return hours * 3600 + minutes * 60 + seconds + float("0" + (match[4] or ".") + "0")


def _seconds(value: object) -> float | None:
    if isinstance(value, str):
        return _start(value)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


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
    hours, minutes, seconds = (int(part or 0) for part in match.groups()[:3])
    return hours * 3600 + minutes * 60 + seconds or None


def _date(text: str) -> datetime | None:
    text = re.sub(r"([+-]\d\d):(\d\d)$", r"\1\2", text)  # the first parser would take +01:00 for UTC
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            date = parse(text)
            return (date if date.tzinfo else date.replace(tzinfo=UTC)).astimezone(UTC)
        except (ValueError, OverflowError):
            continue
    return None
