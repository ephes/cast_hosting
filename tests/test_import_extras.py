"""Chapters, transcripts and people of a moved podcast."""

import contextlib
import json

import pytest
from cast.models import Audio, ChapterMark, Contributor, Episode, EpisodeContributor, Transcript
from cast.transcripts.interchange import read_transcript
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from podcast_feed_reader import FeedError, parse_feed
from wagtail.images import get_image_model

from hosting import feed_extras

from .old_host import OLD_FEED, item, rss
from .test_import import stop, titles

HOST = "https://old.example.com"
VTT = """WEBVTT

00:00:00.000 --> 00:00:01.500
<v Eva>Hallo &amp; willkommen.

00:00:01.500 --> 00:00:02.000
<v Ben>Hi.

00:00:02.000 --> 00:00:03.000
<v Unbekannt>Wer bin ich?
"""
JSON = {"segments": [{"startTime": 0, "endTime": 1, "speaker": "Eva", "body": "Aus dem JSON kommt das."}]}
PEOPLE = f"""<podcast:person role="host" href="https://example.social/@eva"
        img="{HOST}/eva.png">Eva Alt</podcast:person>
    <podcast:person role="guest">Ben</podcast:person>"""
CHAPTERS = """<psc:chapters><psc:chapter start="00:00:00" title="Anfang"/>
    <psc:chapter start="00:00:01.500" title="Ende &amp; aus"/></psc:chapters>"""


def transcripts(number: int, *kinds: str) -> str:
    types = {"vtt": "text/vtt", "json": "application/json", "srt": "application/x-subrip", "html": "text/html"}
    return "".join(f'<podcast:transcript url="{HOST}/{number}.{kind}" type="{types[kind]}"/>' for kind in kinds)


@pytest.fixture
def old_host(internet):
    """Three episodes with everything."""
    items = [
        item(number, PEOPLE + CHAPTERS + f'<podcast:chapters url="{number}.chapters"/>' + transcripts(number, "vtt"))
        for number in (3, 2, 1)
    ]
    internet[OLD_FEED] = rss(*items)
    internet[f"{HOST}/eva.png"] = internet[f"{HOST}/cover"]
    chapters = [{"startTime": 0, "title": "Anfang", "url": f"{HOST}/a"}, {"startTime": 1.5, "title": "Ende & aus"}]
    for number in (1, 2, 3):
        internet[f"{HOST}/{number}.vtt"] = VTT.encode()
        internet[f"{HOST}/{number}.chapters"] = json.dumps({"chapters": chapters}).encode()
    return internet


def last_step(output: str) -> str:
    return output.splitlines()[-1]


def counts() -> list[int]:
    models = [Episode, Audio, ChapterMark, Transcript, Contributor, EpisodeContributor, get_image_model()]
    return [model.objects.count() for model in models]


def test_the_new_feed_has_what_the_old_one_had(run, old_host, new_feed, client, tmp_path):
    assert last_step(run()) == "extras 3/3: ok"

    old, new = parse_feed(old_host[OLD_FEED], OLD_FEED), new_feed()
    for before, after in zip(old.episodes, new.episodes, strict=True):
        assert after.chapters == before.chapters
        assert [(p.name, p.role, p.link) for p in after.people] == [(p.name, p.role, p.link) for p in before.people]
        assert [bool(person.image_url) for person in after.people] == [True, False]
        assert [transcript.type for transcript in after.transcripts] == ["text/vtt", "application/json"]
        for address in (after.transcripts[0].url, after.transcripts[1].url):
            response = client.get(address)
            passages = read_transcript(b"".join(response) if response.streaming else response.content)
            # A name that belongs to nobody of the episode is not shown.
            assert [(p.start_ms, p.speaker, p.text) for p in passages] == [
                (0, "Eva Alt", "Hallo & willkommen."),
                (1500, "Ben", "Hi."),
                (2000, "", "Wer bin ich?"),
            ]
        chapters = client.get(after.chapters_url).json()["chapters"]
        assert chapters == [
            {"startTime": 0, "title": "Anfang", "url": f"{HOST}/a"},
            {"startTime": 1.5, "title": "Ende & aus"},
        ]
    page = client.get("/show/folge-2/").content.decode()
    assert "Eva Alt" in page
    assert "Hallo" in client.get("/show/folge-2/transcript/").content.decode()

    eva = Contributor.objects.get(display_name="Eva Alt")
    assert (eva.default_role, eva.links.get().service) == ("host", "mastodon")
    # one picture for all episodes, and the cover
    assert old_host.loaded.count(f"{HOST}/eva.png") == 1
    assert counts() == [3, 3, 6, 3, 2, 6, 2]


def test_a_second_run_loads_and_changes_nothing(run, old_host):
    run()
    before = counts(), list(Episode.objects.values_list("latest_revision", flat=True))
    old_host.loaded.clear()
    # What the customer changed stays.
    ChapterMark.objects.filter(title="Anfang").update(title="Von mir")
    Contributor.objects.filter(display_name="Ben").update(short_bio="Von mir")

    assert last_step(run()) == "extras 3/3: ok"

    assert (counts(), list(Episode.objects.values_list("latest_revision", flat=True))) == before
    assert [url for url in old_host.loaded if not url.endswith("/cover")] == []
    assert ChapterMark.objects.filter(title="Von mir").count() == 3


def test_episodes_that_came_without_extras_get_them_later(run, old_host):
    """As on a site that moved before the import knew about them."""
    everything = old_host[OLD_FEED]
    old_host[OLD_FEED] = rss(item(3), item(2), item(1))
    assert last_step(run()) == "episodes 3/3: 3 episodes imported."
    episode = Episode.objects.get(title="Folge 2")
    episode.title = "Vom Kunden umbenannt"
    episode.save_revision().publish()
    dates = dict(Episode.objects.values_list("pk", "visible_date"))

    old_host[OLD_FEED] = everything
    assert last_step(run()) == "extras 3/3: ok"

    assert titles() == ["Folge 1", "Vom Kunden umbenannt", "Folge 3"]
    assert dict(Episode.objects.values_list("pk", "visible_date")) == dates
    assert counts() == [3, 3, 6, 3, 2, 6, 2]
    # The editor shows the people too: they are in the latest revision.
    for episode in Episode.objects.all():
        assert len(episode.get_latest_revision_as_object().contributor_assignments.all()) == 2


def test_what_fails_is_named_and_comes_with_the_next_run(run, old_host):
    names = ("2.mp3", "1.vtt", "3.chapters", "eva.png")
    lost = {name: old_host.pop(f"{HOST}/{name}") for name in names}
    old_host[OLD_FEED] = old_host[OLD_FEED].replace(b"psc:chapter ", b"psc:nothing ")
    old_host[f"{HOST}/2.mp3"] = lost["2.mp3"]

    out = run()  # the podcast has moved, so this is no error

    assert titles() == ["Folge 1", "Folge 2", "Folge 3"]
    problem = "old.example.com answers with the error 404."
    assert last_step(out) == (
        "extras 3/3: Episodes without their chapters: 1. Episodes without their transcript: 1. "
        f"People without their picture: 1. “Folge 3”: The chapters are missing: {problem} "
        f"“Folge 1”: The transcript is missing: {problem} “Eva Alt”: The picture is missing: {problem}"
    )
    old_host.update({f"{HOST}/{name}": content for name, content in lost.items()})
    assert last_step(run()) == "extras 3/3: ok"
    assert counts() == [3, 3, 6, 3, 2, 6, 2]


def test_broken_files_are_named(run, old_host):
    old_host[f"{HOST}/1.vtt"] = b"<html>not here</html>"
    old_host[f"{HOST}/eva.png"] = b"<svg/>"
    old_host[f"{HOST}/1.chapters"] = b"<html>"  # the feed has them too
    message = last_step(run())
    assert "“Folge 1”: The transcript is missing: The file cannot be read." in message
    assert "“Eva Alt”: The picture is missing: it is not a JPEG, PNG, WebP or GIF image." in message
    assert "chapters" not in message
    assert ChapterMark.objects.filter(link=None).count() == 4


def test_something_unexpected_does_not_stop_the_others(run, old_host, monkeypatch):
    monkeypatch.setattr(feed_extras, "read_transcript", lambda content: 1 / 0)
    assert "“Folge 3”: The transcript is missing: Its data is not valid." in last_step(run())
    assert counts() == [3, 3, 6, 0, 2, 6, 2]


@pytest.mark.parametrize(
    ("kinds", "loaded", "text"),
    [
        (("html", "json", "srt", "vtt"), ["vtt"], "Hallo & willkommen."),
        (("srt", "json"), ["json"], "Aus dem JSON kommt das."),
        (("html", "srt"), ["srt"], "Aus dem SRT."),
        (("json", "srt", "broken vtt"), ["vtt", "json"], "Aus dem JSON kommt das."),
    ],
)
def test_the_best_transcript_is_taken(run, old_host, kinds, loaded, text):
    broken = "broken vtt" in kinds
    old_host[OLD_FEED] = rss(item(1, transcripts(1, *(kind.removeprefix("broken ") for kind in kinds))))
    old_host[f"{HOST}/1.vtt"] = b"WEBVTT" if broken else VTT.encode()
    old_host[f"{HOST}/1.json"] = json.dumps(JSON).encode()
    old_host[f"{HOST}/1.srt"] = b"1\n00:00:00,000 --> 00:00:01,000\nAus dem SRT.\n"
    assert last_step(run()) == "extras 1/1: ok"
    assert [url for url in old_host.loaded if "/1." in url and "mp3" not in url] == [f"{HOST}/1.{e}" for e in loaded]
    transcript = Transcript.objects.get()
    assert transcript.podlove_data["transcripts"][0]["text"] == text
    assert transcript.dote_data["lines"][0]["text"] == text
    assert read_transcript(transcript.vtt.read())[0].text == text


def test_a_transcript_without_times_is_named(run, old_host):
    old_host[OLD_FEED] = rss(item(1, transcripts(1, "html")))
    assert last_step(run()).endswith("The transcript is missing: The old host only offers it without times.")


def test_an_old_host_that_does_not_answer_is_asked_only_a_few_times(run, old_host, monkeypatch):
    def download(url, output, **limits):
        if url.endswith("/cover"):
            return load(url, output, **limits)
        asked.append(url)
        raise FeedError("timeout", "old.example.com takes too long to answer.")

    asked, load = [], old_host.download
    # The newest episode has no transcript at all: nothing is missing there.
    old_host[OLD_FEED] = rss(
        *(item(number, CHAPTERS + transcripts(number, "vtt", "json")) for number in range(1, 9)), item(9, CHAPTERS)
    )
    monkeypatch.setattr(feed_extras, "download", download)
    message = last_step(run())
    assert message.startswith(
        "extras 9/9: Episodes without their transcript: 8. “Folge 8”: The transcript is missing: "
    )
    assert len(asked) == 5
    assert ChapterMark.objects.count() == 18


def test_only_timeouts_in_a_row_count():
    def answer(code):
        if code == "picture":
            raise ValueError("it has too many pixels.")
        if code:
            raise FeedError(code, "example.com takes too long to answer.")
        answered.append(code)

    old_host, answered = feed_extras.OldHost(), []
    for code in [*["timeout"] * 4, "picture", *["timeout"] * 4, "unreachable", *["timeout"] * 4, None, None]:
        with contextlib.suppress(FeedError, ValueError):
            old_host.ask("pictures", answer, code)
    assert len(answered) == 2
    for _ in range(5):
        with pytest.raises(FeedError):
            old_host.ask("pictures", answer, "timeout")
    for _ in range(2):
        with pytest.raises(FeedError, match="example.com takes too long"):
            old_host.ask("pictures", answer, None)
    old_host.ask("chapters", answer, None)
    assert len(answered) == 3


def test_people_with_the_same_name_are_one_person(run, old_host):
    def person(name, role="host", more=""):
        return f'<podcast:person role="{role}" {more}>{name}</podcast:person>'

    old_host[OLD_FEED] = rss(
        item(3, person("Eva  ALT", more='href="https://github.com/eva"') + person("eva alt") + person("李")),
        item(2, person("Eva Alt", "guest", 'href="https://www.youtube.com/@eva"') + person("王")),
        item(1, person("Ada", "audio editor")),
    )
    assert last_step(run()) == "extras 3/3: ok"
    assert sorted(Contributor.objects.values_list("slug", flat=True)) == ["eva-alt", "person", "person-2"]
    assert list(Contributor.objects.get(slug="eva-alt").links.values_list("service", flat=True)) == [
        "github",
        "youtube",
    ]
    # Those who are neither host nor guest stay out.
    assert EpisodeContributor.objects.count() == 4


def test_a_link_that_cannot_be_stored_is_left_out(run, old_host):
    people = "".join(
        f'<podcast:person href="{link}">{name}</podcast:person>'
        for name, link in {"A": "https://a b/", "B": "https://example.com/" + "b" * 500, "C": "javascript:c"}.items()
    )
    old_host[OLD_FEED] = rss(item(1, people))
    assert last_step(run()) == "extras 1/1: ok"
    assert [assignment.link for assignment in EpisodeContributor.objects.all()] == [None] * 3


def test_an_episode_with_a_draft_keeps_it(run, old_host):
    everything = old_host[OLD_FEED]
    old_host[OLD_FEED] = rss(item(3), item(2), item(1))
    run()
    episode = Episode.objects.get(title="Folge 2")
    episode.title = "Entwurf"
    episode.save_revision()
    Episode.objects.get(title="Folge 1").unpublish()

    old_host[OLD_FEED] = everything
    assert last_step(run()) == (
        "extras 3/3: Episodes without their people: 1. "
        "“Folge 2”: The people are missing: The episode has changes that are not published."
    )
    episode.refresh_from_db()
    assert (episode.title, episode.get_latest_revision_as_object().title) == ("Folge 2", "Entwurf")
    assert titles() == ["Folge 2", "Folge 3"]

    episode.get_latest_revision().publish()
    assert last_step(run()) == "extras 3/3: ok"
    assert EpisodeContributor.objects.filter(episode=episode).count() == 2
    mapping = episode.podcast_audio.transcript.speaker_mappings.get(speaker_label="Eva")
    assert mapping.contributor.display_name == "Eva Alt"  # although the transcript was there first


def test_a_first_name_that_fits_two_people_is_not_guessed(run, old_host):
    old_host[OLD_FEED] = rss(
        item(1, transcripts(1, "vtt") + "".join(f"<podcast:person>Eva {n}</podcast:person>" for n in "AB"))
    )
    run()
    assert not Transcript.objects.get().speaker_mappings.exclude(contributor=None).exists()


def test_a_site_that_already_has_a_transcript_keeps_it(run, old_host):
    everything = old_host[OLD_FEED]
    old_host[OLD_FEED] = rss(item(1))
    run()
    mine = Transcript(audio=Audio.objects.get())
    mine.vtt.save("mine.vtt", ContentFile(b"WEBVTT"))
    old_host[OLD_FEED] = everything
    run()
    assert Audio.objects.get(title="Folge 1").transcript.vtt.read() == b"WEBVTT"


def test_the_customer_may_be_faster(run, old_host, monkeypatch):
    """While something of the old host is loading, the customer does the same work in the CMS."""

    def load_image(url, name):
        if name != "cover":
            Contributor.objects.filter(display_name="Eva Alt").update(avatar=mine)
        return image(url, name)

    def read_chapters(url):
        audio = Audio.objects.get(title=f"Folge {url[-10]}")
        ChapterMark.objects.create(audio=audio, start="00:00:07", title="Von mir")
        return chapters(url)

    image, chapters = feed_extras.load_image, feed_extras.read_chapters
    monkeypatch.setattr(feed_extras, "load_image", load_image)
    monkeypatch.setattr(feed_extras, "read_chapters", read_chapters)
    old_host[OLD_FEED] = rss(item(1))
    run()
    mine = get_image_model().objects.get()
    old_host[OLD_FEED] = rss(item(1, PEOPLE + '<podcast:chapters url="1.chapters"/>'))
    assert last_step(run()) == "extras 1/1: ok"
    assert Contributor.objects.get(display_name="Eva Alt").avatar == mine
    assert [mark.title for mark in ChapterMark.objects.all()] == ["Von mir"]


def test_people_that_the_customer_adds_meanwhile_stay(run, old_host, monkeypatch):
    old_host[OLD_FEED] = rss(item(1))
    run()
    episode = Episode.objects.get()
    waits = feed_extras.stop_waits

    def stop_waits():
        if not Contributor.objects.exists():
            me = Contributor.objects.create(display_name="Ich", slug="ich")
            EpisodeContributor.objects.create(episode=episode, contributor=me)
        return waits()

    monkeypatch.setattr(feed_extras, "stop_waits", stop_waits)
    old_host[OLD_FEED] = rss(item(1, PEOPLE))
    run()
    assert [str(assignment.contributor) for assignment in EpisodeContributor.objects.all()] == ["Ich"]


def test_extras_come_from_the_entry_that_moved(run, old_host):
    video = item(3, PEOPLE).replace("alt-3", "alt-1").replace("<enclosure", "<nothing")
    old_host[OLD_FEED] = rss(video, item(1, '<podcast:person role="guest">Ada</podcast:person>'))
    run()
    assert [str(assignment.contributor) for assignment in EpisodeContributor.objects.all()] == ["Ada"]


def test_chapters_after_the_first_day_are_named(run, old_host):
    old_host[f"{HOST}/1.chapters"] = b'{"chapters": [{"startTime": 86400, "title": "a"}]}'
    old_host[OLD_FEED] = rss(item(1, '<podcast:chapters url="1.chapters"/>'))
    assert "The chapters are missing: The file with the chapters cannot be read." in last_step(run())


@pytest.mark.parametrize("name", ["3.chapters", "2.vtt", "eva.png"])
def test_a_stop_leaves_nothing_twice(run, old_host, monkeypatch, name, tmp_path):
    def download(url, output, **limits):
        load(url, output, **limits)
        if url.endswith(name):
            stop()

    load = old_host.download
    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(feed_extras, "download", download)
        patch.setattr(old_host, "download", download)  # read_chapters uses it
        run()
    assert last_step(run()) == "extras 3/3: ok"
    assert counts() == [3, 3, 6, 3, 2, 6, 2]
    files = [path.suffix for path in (tmp_path / "media/cast_transcript").iterdir()]
    assert sorted(files) == [".json"] * 6 + [".vtt"] * 3


def test_a_transcript_that_cannot_be_stored_leaves_no_files(run, old_host, monkeypatch, tmp_path):
    monkeypatch.setattr(feed_extras, "_name_speakers", lambda *args: 1 / 0)
    assert "Episodes without their transcript: 3." in last_step(run())
    assert not Transcript.objects.exists()
    assert list((tmp_path / "media/cast_transcript").iterdir()) == []


def test_episodes_of_the_customer_are_left_alone(run, old_host):
    run(limit=1)
    own = Episode.objects.get()
    assert last_step(run(limit=1)) == "extras 1/1: ok"
    assert own.latest_revision.user == get_user_model().objects.get()
    assert counts()[0] == 1
