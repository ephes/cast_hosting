"""The host from which a podcast moves here."""

import io

from podcast_feed_reader import FeedError, parse_chapters, parse_feed

OLD_FEED = "https://old.example.com/feed.xml"
NEW_FEED = "/show/feed/podcast/mp3/rss.xml"


def item(number: int, more: str = "", notes: str = "") -> str:
    return f"""<item><title>Folge {number}</title><guid isPermaLink="false"> alt-{number}
        </guid><pubDate>Wed, {number:02} Dec 2026 12:00:00 +0100</pubDate>
        <description><![CDATA[{notes or f"<p>Notizen {number}</p>"}]]></description>
        <enclosure url="https://old.example.com/{number}.mp3" type="audio/mpeg" length="1"/>
        <itunes:duration>0:00:{number:02}</itunes:duration>{more}</item>"""


def rss(*items: str, channel: str = "") -> bytes:
    return f"""<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
        xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:psc="http://podlove.org/simple-chapters"><channel><title>Altfunk</title>
        <description>&lt;p&gt;Alles &lt;b&gt;Alte&lt;/b&gt;&lt;script&gt;x&lt;/script&gt;&lt;/p&gt;</description>
        <itunes:subtitle>Früher</itunes:subtitle><itunes:author>Eva</itunes:author>
        <itunes:owner><itunes:email>eva@example.com</itunes:email></itunes:owner>
        <itunes:image href="https://old.example.com/cover"/><itunes:type>serial</itunes:type>
        <itunes:category text="Arts"><itunes:category text="Design"/></itunes:category>
        <itunes:explicit>false</itunes:explicit>{channel}{"".join(items)}</channel></rss>""".encode()


class Internet(dict):
    """Addresses with their content; a missing one is a file that the old host does not have."""

    def __init__(self) -> None:
        self.loaded: list[str] = []

    def read_feed(self, url):
        if url not in self:
            raise FeedError("unreachable", "old.example.com answers with the error 404.")
        return parse_feed(self[url], url)

    def read_chapters(self, url):
        content = io.BytesIO()
        self.download(url, content, max_bytes=0, seconds=0)
        return parse_chapters(content.getvalue(), url)

    def download(self, url, output, *, max_bytes, seconds):
        self.loaded.append(url)
        if url not in self:
            raise FeedError("unreachable", "old.example.com answers with the error 404.")
        output.write(self[url])
