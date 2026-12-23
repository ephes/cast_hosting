"""A move: read the feed of the old host, compare it with the feed of this site."""

import io
import json
import os
import signal
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from cast.models import Audio, Episode, ItunesArtWork, Podcast, Season
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import transaction
from PIL import Image
from podcast_feed_reader import FeedError, parse_feed
from wagtail.test.utils.form_data import nested_form_data, rich_text

from hosting import feed_import
from hosting.feed_import import only_one_import
from hosting.show_notes import clean_html, split_notes

FEEDS = Path(__file__).parent.parent / "packages/podcast-feed-reader/tests/feeds"
OLD_FEED = "https://old.example.com/feed.xml"
NEW_FEED = "/show/feed/podcast/mp3/rss.xml"


def item(number: int, more: str = "", notes: str = "") -> str:
    return f"""<item><title>Folge {number}</title><guid isPermaLink="false"> alt-{number}
        </guid><pubDate>Wed, {number:02} Dec 2026 12:00:00 +0100</pubDate>
        <description><![CDATA[{notes or f"<p>Notizen {number}</p>"}]]></description>
        <enclosure url="https://old.example.com/{number}.mp3" type="audio/mpeg" length="1"/>
        <itunes:duration>0:00:{number:02}</itunes:duration>{more}</item>"""


def rss(*items: str, channel: str = "") -> bytes:
    return f"""<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>Altfunk</title>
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

    def download(self, url, output, *, max_bytes, seconds):
        self.loaded.append(url)
        if url not in self:
            raise FeedError("unreachable", "old.example.com answers with the error 404.")
        output.write(self[url])


@pytest.fixture
def internet(monkeypatch, settings, tmp_path, silence):
    settings.DATA_DIR = tmp_path
    settings.MEDIA_ROOT = tmp_path / "media"
    monkeypatch.setattr("hosting.feed_import.MIN_FREE_BYTES", 0)
    internet = Internet()
    monkeypatch.setattr("hosting.feed_import.read_feed", internet.read_feed)
    monkeypatch.setattr("hosting.feed_import.download", internet.download)
    cover = io.BytesIO()
    Image.new("RGB", (30, 30), "red").save(cover, "PNG")
    internet["https://old.example.com/cover"] = cover.getvalue()
    for number in range(1, 10):
        internet[f"https://old.example.com/{number}.mp3"] = silence
    internet[OLD_FEED] = rss(item(3), item(2), item(1))
    return internet


@pytest.fixture
def run(setup_instance, internet):
    setup_instance()

    def run(**options) -> str:
        out = io.StringIO()
        call_command("import_feed", OLD_FEED, **options, stdout=out)
        return out.getvalue()

    return run


@pytest.fixture
def new_feed(client):
    def new_feed():
        client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
        response = client.get(NEW_FEED)
        assert response.status_code == 200
        return parse_feed(response.content, "https://podcast.example.com" + NEW_FEED)

    return new_feed


def titles() -> list[str]:
    return list(Episode.objects.live().order_by("visible_date").values_list("title", flat=True))


def test_the_new_feed_is_like_the_old_one(run, internet, new_feed, client, silence):
    internet[OLD_FEED] = rss(
        item(
            2,
            "<itunes:season>2</itunes:season><itunes:episode>7</itunes:episode><itunes:explicit>yes</itunes:explicit>",
        ),
        item(1, "<itunes:episodeType>trailer</itunes:episodeType>"),
    )
    assert run().splitlines()[-1] == "episodes 2/2: 2 episodes imported."

    old, new = parse_feed(internet[OLD_FEED]), new_feed()
    assert new.title == "Testfunk"  # chosen when the site was set up
    for field in ("subtitle", "author", "email", "categories", "type", "explicit"):
        assert getattr(new, field) == getattr(old, field)
    assert new.description == "<p>Alles <b>Alte</b></p>"
    assert new.image_url.startswith("https://podcast.example.com/media/")
    for before, after in zip(old.episodes, new.episodes, strict=True):
        for field in ("guid", "title", "published_at", "duration", "season", "number", "type"):
            assert getattr(after, field) == getattr(before, field)
        assert after.audio_size == len(silence)
        audio = client.get(after.audio_url.removeprefix("https://podcast.example.com"))
        assert b"".join(audio.streaming_content) == silence
    assert [episode.explicit for episode in new.episodes] == ["yes", "no"]

    page = client.get("/show/folge-2/").content.decode()
    assert "Notizen 2" in page
    assert "<cast-audio-player" in page
    assert Podcast.objects.get().cover_image is not None


@pytest.mark.parametrize("name", sorted(path.stem for path in FEEDS.glob("*.xml")))
def test_known_feeds(name, run, internet, new_feed, silence):
    internet[OLD_FEED] = (FEEDS / f"{name}.xml").read_bytes()
    old = parse_feed(internet[OLD_FEED])
    internet[old.image_url] = internet["https://old.example.com/cover"]
    internet.update({episode.audio_url: silence for episode in old.episodes})
    run()

    fields = ("guid", "title", "published_at", "duration", "number", "type")
    new = new_feed()
    assert [[getattr(e, f) for f in fields] for e in new.episodes] == [
        [getattr(e, f) for f in fields] for e in old.episodes
    ]
    for episode in Episode.objects.all():
        assert "once more" not in str(episode.body)
        assert "Invented notes" in str(episode.body)


def test_a_second_run_changes_nothing(run, internet):
    run()
    episode = Episode.objects.get(title="Folge 2")
    episode.title = "Vom Kunden umbenannt"
    episode.save_revision().publish()
    Episode.objects.get(title="Folge 1").unpublish()
    internet.loaded.clear()

    assert run().splitlines()[-1] == "episodes 3/3: 0 episodes imported, 3 already there."

    assert internet.loaded == []
    assert titles() == ["Vom Kunden umbenannt", "Folge 3"]
    assert Podcast.objects.get().revisions.count() == 2
    assert Episode.objects.count() == Audio.objects.count() == 3
    assert ItunesArtWork.objects.count() == 1


def edit_podcast(**changes) -> None:
    """Save a draft as the customer does in the CMS."""
    podcast = Podcast.objects.get()
    for name, value in changes.items():
        setattr(podcast, name, value)
    podcast.save_revision(user=get_user_model().objects.get())


def test_an_edited_podcast_page_stays_as_it_is(run, internet):
    cover = internet.pop("https://old.example.com/cover")
    with pytest.raises(CommandError, match="The cover is missing"):
        run()
    edit_podcast(subtitle="Entwurf")
    internet["https://old.example.com/cover"] = cover
    run()
    podcast = Podcast.objects.get()
    assert (podcast.subtitle, podcast.itunes_artwork) == ("Früher", None)
    assert podcast.get_latest_revision_as_object().subtitle == "Entwurf"


def test_a_podcast_page_edited_during_the_download_stays_as_it_is(run, monkeypatch):
    def edit(url):
        edit_podcast(subtitle="Entwurf")
        return load(url)

    load = feed_import._load_cover
    monkeypatch.setattr(feed_import, "_load_cover", edit)
    run()
    assert Podcast.objects.get().itunes_artwork is None
    assert Podcast.objects.get().get_latest_revision_as_object().subtitle == "Entwurf"


def test_an_unpublished_podcast_stays_offline(run):
    Podcast.objects.get().unpublish()
    run()
    assert not Podcast.objects.get().live
    assert Episode.objects.count() == 3


def test_a_limit_takes_the_newest_and_a_later_run_the_rest(run, new_feed):
    assert new_feed().episodes == ()
    run(limit=2)
    assert len(new_feed().episodes) == 2  # at once, although the feed is cached
    assert titles() == ["Folge 2", "Folge 3"]
    run(limit=2)
    assert titles() == ["Folge 2", "Folge 3"]
    run()
    assert titles() == ["Folge 1", "Folge 2", "Folge 3"]


def test_a_missing_file_does_not_stop_the_others(run, internet, silence):
    del internet["https://old.example.com/2.mp3"]
    internet["https://old.example.com/3.mp3"] = b"ID3 looks like audio"
    with pytest.raises(CommandError, match="2 of 3 episodes are missing.*“Folge 2”: old.example.com answers"):
        run()
    assert titles() == ["Folge 1"]
    assert Audio.objects.count() == 1

    internet["https://old.example.com/2.mp3"] = internet["https://old.example.com/3.mp3"] = silence
    run()
    assert titles() == ["Folge 1", "Folge 2", "Folge 3"]


def test_audio_is_written_to_the_disk_once(run, monkeypatch, tmp_path, silence):
    moved = []
    rename = os.rename
    monkeypatch.setattr(os, "rename", lambda old, new: (moved.append(str(old)), rename(old, new)))
    run()
    assert moved.count(str(tmp_path / "import.tmp")) == 3
    assert [path.read_bytes() for path in (tmp_path / "media/cast_audio").iterdir()] == [silence] * 3


def test_audio_is_written_steadily(monkeypatch, tmp_path):
    clock, events = [100.0], []

    def sleep(seconds):
        events.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(feed_import, "WRITE_BLOCK", 100)
    monkeypatch.setattr(feed_import, "WRITE_BYTES_PER_SECOND", 100)
    monkeypatch.setattr(feed_import, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(feed_import.os, "fsync", lambda _: events.append((tmp_path / "audio").stat().st_size))
    with (tmp_path / "audio").open("wb") as file:
        writer = feed_import.SteadyWriter(file)
        for _ in range(5):
            writer.write(b"x" * 50)
        clock[0] += 5  # a slow old host: no waiting on top, and nothing to catch up on later
        writer.write(b"x" * 50)
        writer.write(b"x" * 100)
    # each block is on the disk before the pause
    assert events == [100, 1.0, 200, 1.0, 300, 0.0, 400, 1.0]
    assert (tmp_path / "audio").read_bytes() == b"x" * 400


def test_the_rest_of_an_audio_file_counts_as_well(run, internet, monkeypatch):
    pauses = []
    monkeypatch.setattr(feed_import, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=pauses.append))
    run(limit=2)
    size = len(internet["https://old.example.com/1.mp3"])
    assert size < feed_import.WRITE_BLOCK
    assert pauses == [size / feed_import.WRITE_BYTES_PER_SECOND] * 2


def test_an_old_host_that_fails_all_the_time_is_left_alone(run, internet):
    internet[OLD_FEED] = rss(*(item(number + 10) for number in range(10)))
    with pytest.raises(CommandError, match="10 of 10 episodes are missing"):
        run()
    assert len(internet.loaded) == 1 + 5


def stop() -> None:
    os.kill(os.getpid(), signal.SIGTERM)  # systemctl stop


def test_a_stop_while_loading_leaves_nothing_behind(run, internet, monkeypatch, tmp_path):
    def download(url, output, **limits):
        internet.download(url, output, **limits)
        if url.endswith("/2.mp3"):
            stop()

    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(feed_import, "download", download)
        run()
    assert titles() == ["Folge 3"]
    assert not (tmp_path / "import.tmp").exists()

    run()
    assert titles() == ["Folge 1", "Folge 2", "Folge 3"]


@pytest.mark.parametrize("place", ["size_to_metadata", "save"])
def test_a_stop_while_storing_waits_for_the_episode(run, monkeypatch, tmp_path, place):
    original = getattr(Audio, place)

    def stopped(self, *args, **kwargs):
        if self.title == "Folge 2":
            stop()
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(Audio, place, stopped)
        run()
    assert titles() == ["Folge 2", "Folge 3"]
    assert len(list((tmp_path / "media/cast_audio").iterdir())) == 2


def test_a_crash_while_storing_leaves_no_half_episode(run, monkeypatch, tmp_path):
    with monkeypatch.context() as patch, pytest.raises(ZeroDivisionError):
        patch.setattr(Episode, "save_revision", lambda *args, **kwargs: 1 / 0)
        run()
    assert not Episode.objects.exists()
    assert not Audio.objects.exists()
    assert list((tmp_path / "media/cast_audio").iterdir()) == []


def test_an_error_after_the_commit_keeps_the_audio(run, monkeypatch, tmp_path):
    @contextmanager
    def atomic():
        with transaction.atomic():
            yield
        if Episode.objects.exists():
            raise RuntimeError

    monkeypatch.setattr(feed_import, "transaction", SimpleNamespace(atomic=atomic))
    with pytest.raises(RuntimeError):
        run()
    assert Episode.objects.count() == Audio.objects.count() == 1
    assert len(list((tmp_path / "media/cast_audio").iterdir())) == 1


def test_episodes_that_cannot_be_moved_are_named(run, internet):
    without_audio = item(4).replace("<enclosure", "<nothing")
    without_date = item(5).replace("pubDate", "nothing")
    internet[OLD_FEED] = rss(item(1), item(1), without_audio, without_date)
    out = run()
    assert "1 episode imported, 3 left out." in out
    assert "“Folge 4” has no audio." in out
    assert "“Folge 5” has no valid date." in out
    assert "“Folge 1” has the same GUID as another episode." in out


@pytest.mark.parametrize("cover", [None, b"<svg/>"])
def test_a_broken_cover_is_reported_after_the_episodes(run, internet, cover):
    good = internet.pop("https://old.example.com/cover")
    if cover:
        internet["https://old.example.com/cover"] = cover
    with pytest.raises(CommandError, match="^The cover is missing: "):
        run()
    assert len(titles()) == 3

    internet["https://old.example.com/cover"] = good
    run()
    assert Podcast.objects.get().itunes_artwork is not None


def test_a_cover_with_too_many_pixels(run, monkeypatch):
    monkeypatch.setattr("hosting.feed_import.COVER_MAX_PIXELS", 899)
    with pytest.raises(CommandError, match="too many pixels"):
        run()


def test_progress_for_the_hosting(run, internet):
    lost = internet.pop("https://old.example.com/2.mp3")
    out = io.StringIO()
    with pytest.raises(CommandError):
        call_command("import_feed", OLD_FEED, progress_json=True, stdout=out)
    steps = [json.loads(line) for line in out.getvalue().splitlines()]
    assert all(list(step) == ["name", "state", "message", "current", "total"] for step in steps)
    assert [(step["name"], step["state"], step["current"], step["total"]) for step in steps] == [
        ("feed", "running", None, None),
        ("feed", "ok", None, None),
        ("podcast", "running", None, None),
        ("podcast", "ok", None, None),
        ("episodes", "running", 0, 3),
        ("episodes", "running", 0, 3),
        ("episodes", "running", 1, 3),
        ("episodes", "running", 2, 3),
        ("episodes", "running", 2, 3),
        ("episodes", "failed", 2, 3),
    ]
    assert steps[1]["message"] == "Altfunk: 3 episodes"

    # The next run counts on from there.
    internet["https://old.example.com/2.mp3"] = lost
    out = io.StringIO()
    call_command("import_feed", OLD_FEED, progress_json=True, stdout=out)
    steps = [json.loads(line) for line in out.getvalue().splitlines()][-2:]
    assert [(step["state"], step["current"], step["total"]) for step in steps] == [("running", 2, 3), ("ok", 3, 3)]


def test_an_unexpected_error_ends_the_current_step(run, monkeypatch):
    monkeypatch.setattr("hosting.feed_import._store_episode", lambda *args: 1 / 0)
    out = io.StringIO()
    with pytest.raises(ZeroDivisionError):
        call_command("import_feed", OLD_FEED, stdout=out)
    assert out.getvalue().endswith("episodes: An unexpected error stopped the import.\n")


def test_dry_run_only_reads(run, internet):
    assert run(dry_run=True, limit=2).splitlines()[-1] == "episodes: 2 episodes would be imported."
    assert internet.loaded == []
    assert not Episode.objects.exists()
    assert Podcast.objects.get().subtitle == ""


def test_an_unreachable_feed(run, internet):
    del internet[OLD_FEED]
    with pytest.raises(CommandError, match="answers with the error 404"):
        run()


def test_without_a_podcast_page(db, internet):
    with pytest.raises(CommandError, match="run setup_instance first"):
        call_command("import_feed", OLD_FEED, stdout=io.StringIO())


def test_one_import_at_a_time(run):
    with only_one_import(), pytest.raises(CommandError, match="Another import is still running"):
        run()


def test_a_full_disk_stops_the_import(run, monkeypatch):
    monkeypatch.setattr("hosting.feed_import.MIN_FREE_BYTES", 1 << 100)
    with pytest.raises(CommandError, match="3 of 3 episodes are missing.*not enough free space"):
        run()


def test_titles_without_letters_and_the_same_title_twice(run, internet):
    internet[OLD_FEED] = rss(
        item(1).replace("Folge 1", "🎉"), item(2).replace("Folge 2", "X"), item(3).replace("Folge 3", "X")
    )
    run()
    slugs = {episode.slug for episode in Episode.objects.filter(title="X")}
    assert slugs == {"x", "x-2"}
    assert Episode.objects.get(title="🎉").slug.startswith("episode-")


def test_the_audio_tells_its_length_if_the_feed_does_not(run, internet):
    internet[OLD_FEED] = rss(item(5).replace("itunes:duration", "nothing"))
    run()
    assert Audio.objects.get().duration.seconds == 1


def test_seasons_are_shared(run, internet):
    season = "<itunes:season>1</itunes:season>"
    internet[OLD_FEED] = rss(item(1, season), item(2, season))
    run()
    assert Season.objects.count() == 1


@pytest.mark.parametrize(
    ("dirty", "clean"),
    [
        ('<p onclick="x" style="y">a<script>b</script><!-- c --></p>', "<p>a</p>"),
        ('<a href="javascript:x">a</a><br>', "<a>a</a><br/>"),
        ('<a href="JaVa\tscript:x" title="t">a</a><br>', "<a>a</a><br/>"),
        (
            '<a href="https://example.com/?a=1&amp;b=2">a</a><hr>',
            '<a href="https://example.com/?a=1&amp;b=2">a</a><hr/>',
        ),
        ('<p><img src="https://example.com/pixel.gif">a<iframe src="x">b</iframe></p>', "<p>a</p>"),
        ("<p><![CDATA[><script>x</script>]]>a</p>", "<p>a</p>"),
        ("<h1>a</h1><div>b</div><div><p>c</p></div>", "<h2>a</h2><p>b</p><p>c</p>"),
        ("<header><h2>Title</h2></header><section>a<br>b</section>", "a<br/>b"),
        (
            "One & two\nthree\n\nhttps://example.com",
            '<p>One &amp; two<br/>three</p>\n<p><a href="https://example.com">https://example.com</a></p>',
        ),
        ('See <a href="https://example.com">a</a>\n\nb', '<p>See <a href="https://example.com">a</a></p>\n<p>b</p>'),
        ("", ""),
    ],
)
def test_show_notes_are_cleaned(dirty, clean):
    assert clean_html(dirty) == clean


def test_the_list_of_episodes_gets_the_first_paragraph():
    assert split_notes("<h2>a</h2><p>b &amp; c</p>\n<ul><li>d</li></ul>e") == (
        "<h2>a</h2><p>b &amp; c</p>",
        "<ul><li>d</li></ul>e",
    )
    assert split_notes("<ul><li><p>a</p></li></ul>") == ("<ul><li><p>a</p></li></ul>", "")


def test_editing_a_moved_podcast_keeps_cover_and_categories(run, client, new_feed):
    """The CMS offers Apple's list; what the old feed had stays until somebody chooses something else."""
    run()
    podcast = Podcast.objects.get()
    podcast.itunes_categories = '{"Technology":["Podcasting","Gadgets"],"Education":["How To"]}'
    podcast.save_revision().publish()
    before = new_feed()
    client.force_login(get_user_model().objects.get())
    form = client.get(f"/cms/pages/{podcast.pk}/edit/").context["form"]
    data = nested_form_data({name: form[name].value() for name in form.fields if form[name].value() is not None})
    data |= {"description": rich_text("<p>Neu</p>"), "action-publish": "1"}
    assert client.post(f"/cms/pages/{podcast.pk}/edit/", data).status_code == 302

    changed = Podcast.objects.get()
    assert "Neu" in changed.description
    assert (changed.itunes_categories, changed.itunes_artwork) == (podcast.itunes_categories, podcast.itunes_artwork)
    after = new_feed()
    assert (list(after.categories.items()), after.image_url) == (list(before.categories.items()), before.image_url)
    assert before.categories and before.image_url
