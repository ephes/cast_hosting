from datetime import UTC, datetime
from pathlib import Path

import pytest

from podcast_feed_reader import FeedError, parse_feed

FEEDS = Path(__file__).parent / "feeds"


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


# file: (title, author, categories, explicit), then for the newest episode
# (guid, title, date, end of the audio address, audio size, duration, number, type, explicit, extras)
EXPECTED = {
    "python-podcast": (
        ("Python Podcast", "Jochen Wersdörfer / Dominik Geldmacher", {"Technology": ["Software How-To", "Tech News"]}),
        ("3c405717-c3d6-4ede-8068-495e19d6fcce", "Data Science", utc(2025, 12, 8, 13, 40)),
        ("/cast_audio/pp_67.mp3", 85237778, 6074, None, "", "no", {"transcripts"}),
    ),
    "talk-python": (
        ("Talk Python To Me", "Michael Kennedy", {"Technology": []}),
        ("1552cdec-fbb2-4786-ba9d-e80f4ecb2401", "#549: Great Docs", utc(2026, 5, 25, 22, 11, 29)),
        ("/episodes/download/549/great-docs.mp3", 64548612, 4020, 549, "", "no", {"transcripts"}),
    ),
    "changelog-master": (
        ("The Changelog: Software Development, Open Source", "Changelog Media", {"Technology": []}),
        ("changelog.com/1/2826", "MCP on Code Mode (Interview)", utc(2026, 5, 15, 21)),
        ("/podcast/681/the-changelog-681.mp3", 165576140, 6892, None, "full", "no", {"chapters", "people"}),
    ),
    "atp": (
        ("Accidental Tech Podcast", "Marco Arment, Casey Liss, John Siracusa", {"Technology": []}),
        ("z2eydlm0aejxtnbm", "692: A Thinking Hitch", utc(2026, 5, 21, 21, 51, 57)),
        ("/z2eydlm0aejxtnbm/atp692.mp3", 121752086, 7601, 692, "", "", set()),
    ),
    "podcasting-2-0": (
        ("Podcasting 2.0", "Podcast Index LLC", {"News & Politics": [], "Technology": []}),
        ("PC20-260", "Episode 260: Tennessee Trickshot", utc(2026, 5, 15, 19, 34, 15)),
        ("/PC20-260-2026-05-15-Final.mp3", 70363667, 5862, None, "", "no", {"chapters", "transcripts", "people"}),
    ),
    "99-invisible": (
        ("99% Invisible", "Roman Mars", {"Arts": ["Design"]}),
        ("abd24a40-cd16-4458-9e8c-281525e68e9f", "Drug Story: Ivermectin", utc(2026, 5, 26, 9)),
        ("&feed=BqbsxVfO", 46834872, 2906, 668, "full", "no", set()),
    ),
    "django-chat": (
        ("Django Chat", "William Vincent and Carlton Gibson", {"Technology": [], "Education": []}),
        ("2c78bb02-8162-44f0-b22d-a188f5bbdb9e", "Django Tasks - Jake Howard", utc(2026, 4, 15, 8)),
        ("&feed=WpQaX_cs", 74615234, 4663, 200, "full", "no", set()),
    ),
}


@pytest.mark.parametrize("name", EXPECTED)
def test_known_feeds(name):
    show, identity, details = EXPECTED[name]
    feed = parse_feed((FEEDS / f"{name}.xml").read_bytes())

    assert (feed.title, feed.author, feed.categories) == show
    assert (feed.explicit, feed.email) == ("no", "mail@example.com")
    assert feed.language and feed.description
    assert feed.image_url.startswith("https://")

    newest, older = feed.episodes
    assert older.published_at < newest.published_at
    assert (newest.guid, newest.title, newest.published_at) == identity
    end, size, duration, number, kind, explicit, extras = details
    assert newest.audio_url.startswith("https://")
    assert newest.audio_url.endswith(end)
    assert (newest.audio_size, newest.duration, newest.season, newest.number) == (size, duration, None, number)
    assert (newest.type, newest.explicit, newest.extras) == (kind, explicit, extras)
    assert (
        '<p>Invented notes with a <a href="https://example.com/link">link</a> &amp; an accent: é.</p>' in newest.notes
    )


def feed_with(item: str = "", channel: str = "", url: str = ""):
    xml = f"""<rss xmlns:itunes="http://www.itunes.com/DTDs/Podcast-1.0.dtd"
        xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel><title> A
        title </title>{channel}<item>{item}</item></channel></rss>"""
    return parse_feed(xml.encode(), url)


def episode_with(item: str, url: str = ""):
    [episode] = feed_with(item, url=url).episodes
    return episode


def test_an_almost_empty_feed():
    feed = feed_with()
    assert (feed.title, feed.author, feed.image_url, feed.categories, feed.type) == ("A title", "", "", {}, "")
    [episode] = feed.episodes
    assert (episode.guid, episode.title, episode.published_at, episode.notes) == ("", "", None, "")
    assert (episode.audio_url, episode.audio_size, episode.duration, episode.season) == ("", None, None, None)


def test_spaces_around_the_guid_do_not_belong_to_it():
    assert episode_with("<guid>\n  abc \t</guid>").guid == "abc"


def test_the_audio_address_stands_in_for_a_missing_guid():
    assert episode_with('<enclosure url="https://example.com/1.mp3"/>').guid == "https://example.com/1.mp3"


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("01:02:03", 3723),
        ("62:03", 3723),
        ("3723", 3723),
        ("1:02:03.5", 3723),
        ("0", None),
        ("", None),
        ("1 hour", None),
        ("-5", None),
    ],
)
def test_duration(text, seconds):
    assert episode_with(f"<itunes:duration>{text}</itunes:duration>").duration == seconds


@pytest.mark.parametrize(
    ("text", "date"),
    [
        ("Wed, 23 Dec 2026 12:54:00 +0100", utc(2026, 12, 23, 11, 54)),
        ("Mi, 23 Dec 2026 11:54 GMT", utc(2026, 12, 23, 11, 54)),
        ("23 Dec 2026 06:54:00 EST", utc(2026, 12, 23, 11, 54)),
        ("2026-12-23T11:54:00Z", utc(2026, 12, 23, 11, 54)),
        ("Wed, 23 Dec 2026 11:54:00", utc(2026, 12, 23, 11, 54)),
        ("yesterday", None),
        ("0001-01-01T00:00:00+01:00", None),
        ("", None),
    ],
)
def test_date(text, date):
    assert episode_with(f"<pubDate>{text}</pubDate>").published_at == date


def test_season_and_number():
    episode = episode_with("<itunes:season>2</itunes:season><itunes:episode>14</itunes:episode>")
    assert (episode.season, episode.number) == (2, 14)
    episode = episode_with("<podcast:season>3</podcast:season><podcast:episode>4.5</podcast:episode>")
    assert (episode.season, episode.number) == (3, None)
    episode = episode_with(f"<itunes:season>0</itunes:season><itunes:episode>{'9' * 5000}</itunes:episode>")
    assert (episode.season, episode.number) == (None, None)


def test_the_audio_is_found_among_other_enclosures():
    episode = episode_with(
        '<enclosure url="https://example.com/1.mp4" type="video/mp4" length="1"/>'
        '<enclosure url="https://example.com/1.M4A?x=1" type="" length="2"/>'
    )
    assert (episode.audio_url, episode.audio_size) == ("https://example.com/1.M4A?x=1", 2)
    assert episode_with('<enclosure url="https://example.com/1.mp4" type="video/mp4"/>').audio_url == ""
    episode = episode_with(
        '<enclosure url="http://[broken/1.mp3" type="audio/mpeg" length="1"/>'
        '<enclosure url="https://example.com:x/1.mp3"/><enclosure url="https:///1.mp3"/>'
        '<enclosure type="audio/mpeg"/><enclosure url="data:audio/mpeg,x" type="audio/mpeg"/>'
        '<enclosure url="https://example.com/1.mp3" type="audio/mpeg" length="2"/>'
    )
    assert (episode.guid, episode.audio_size) == ("https://example.com/1.mp3", 2)


def test_only_web_addresses():
    feed = feed_with(channel="<link>javascript:alert(1)</link><itunes:image href='file:///etc/hosts'/>")
    assert (feed.link, feed.image_url) == ("", "")


def test_addresses_relative_to_the_feed():
    episode = episode_with('<enclosure url="audio/1.mp3"/>', url="https://example.com/show/feed.xml")
    assert episode.audio_url == "https://example.com/show/audio/1.mp3"


def test_oldest_first_feeds_are_turned_around():
    items = "<pubDate>2024-01-01</pubDate></item><item></item><item><pubDate>2025-01-01</pubDate>"
    assert [e.published_at and e.published_at.year for e in feed_with(items).episodes] == [2025, 2024, None]


def test_empty_lines_before_the_declaration():
    assert parse_feed(b'\n\n<?xml version="1.0"?><rss><channel><title>x</title></channel></rss>').title == "x"


ENTITIES = b"""<!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>
<rss><channel><title>&b;</title></channel></rss>"""
EXTERNAL = (
    b"""<!DOCTYPE rss [<!ENTITY a SYSTEM "file:///etc/hosts">]><rss><channel><title>&a;</title></channel></rss>"""
)

# The parser would write the default value into every element.
DEFAULTS = b"""<!DOCTYPE rss [<!ATTLIST a b CDATA "xxxxxxxxxx">]><rss><channel><a/><a/></channel></rss>"""


@pytest.mark.parametrize(
    "xml",
    [
        b"",
        b"<html><body>Hello</body></html>",
        b"<tv><channel><title>x</title></channel></tv>",
        b"<rss><channel>",
        b"\x00\xff",
        ENTITIES,
        EXTERNAL,
        DEFAULTS,
    ],
)
def test_what_is_not_a_feed(xml):
    with pytest.raises(FeedError) as caught:
        parse_feed(xml)
    assert caught.value.code == "not_a_feed"


def test_too_many_elements(monkeypatch):
    monkeypatch.setattr("podcast_feed_reader.feed.MAX_TAGS", 10)
    with pytest.raises(FeedError) as caught:
        parse_feed(b"<rss><channel>" + b"<a/>" * 10 + b"</channel></rss>")
    assert caught.value.code == "too_large"
