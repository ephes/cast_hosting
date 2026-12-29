"""Addresses that a podcast had under an earlier name, and the command that names those of today."""

import io
import json
from datetime import timedelta

import pytest
from cast.models import Audio, Blog, Episode, HomePage, Podcast, Transcript
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import Client
from wagtail.contrib.redirects.models import Redirect
from wagtail.models import PageViewRestriction

HOST = {"HTTP_HOST": "podcast.example.com", "HTTP_X_FORWARDED_PROTO": "https"}
FEEDS = [
    "feed/",
    "feed/rss.xml",
    "feed/atom.xml",
    *(f"feed/podcast/{audio}/{kind}.xml" for audio in ("mp3", "m4a", "oga", "opus") for kind in ("rss", "atom")),
]


@pytest.fixture(autouse=True)
def podcast(setup_instance, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    setup_instance()
    return Podcast.objects.get()


@pytest.fixture
def episode(podcast, silence):
    audio = Audio(user=podcast.owner, title="Eins", duration=timedelta(seconds=1))
    audio.mp3.save("eins.mp3", ContentFile(silence), save=False)
    audio.save(duration=False, cache_file_sizes=False)
    said = {
        "transcripts": [
            {"start": "00:00:00.000", "start_ms": 0, "end": "00:00:01.000", "end_ms": 1000, "text": "Hallo"}
        ]
    }
    Transcript.objects.create(audio=audio, podlove=ContentFile(json.dumps(said).encode(), "t.json"))
    episode = Episode(title="Eins", slug="eins", owner=podcast.owner, podcast_audio=audio)
    podcast.add_child(instance=episode)
    episode.save_revision().publish()
    return episode


@pytest.fixture
def guest():
    return Client(**HOST)


@pytest.fixture
def rename(django_capture_on_commit_callbacks):
    def rename(page, slug: str) -> None:
        """As the CMS does it."""
        page = type(page).objects.get(pk=page.pk)
        page.slug = slug
        with django_capture_on_commit_callbacks(execute=True):
            page.save_revision().publish()

    return rename


def leads_to(guest, old: str, new: str) -> None:
    response = guest.get(old)
    assert (response.status_code, response.get("Location")) == (301, new), old
    assert guest.get(new).status_code == 200, new


def test_every_old_address_of_a_podcast_leads_to_the_newest(podcast, episode, guest, rename):
    feed = guest.get("/show/feed/podcast/mp3/rss.xml").content
    names = ["show", "mein-podcast", "funk", "testfunk"]
    for name in names[1:]:
        rename(podcast, name)
    for name in names[:-1]:
        for place in ["", *FEEDS, "eins/", "eins/transcript/", "eins/twitter-player/"]:
            leads_to(guest, f"/{name}/{place}", f"/testfunk/{place}")
    # Podcast apps know the episodes again.
    guid = f'<guid isPermaLink="false">{episode.uuid}</guid>'.encode()
    assert guid in feed and guid in guest.get("/testfunk/feed/podcast/mp3/rss.xml").content


def test_a_renamed_episode(podcast, episode, guest, rename):
    rename(episode, "erste")
    rename(podcast, "funk")
    for place in ("", "transcript/", "twitter-player/"):
        leads_to(guest, f"/show/eins/{place}", f"/funk/erste/{place}")
        leads_to(guest, f"/show/erste/{place}", f"/funk/erste/{place}")


def test_what_follows_the_address_stays(podcast, guest, rename):
    rename(podcast, "funk")
    assert guest.get("/show/feed/rss.xml?a=1&b=%C3%A4")["Location"] == "/funk/feed/rss.xml?a=1&b=%C3%A4"
    assert guest.head("/show/feed/rss.xml").status_code == 301
    assert guest.get("/show/feed", follow=True).redirect_chain[-1] == ("/funk/feed/", 301)


def test_a_name_that_comes_back(podcast, guest, rename):
    rename(podcast, "funk")
    # A browser that kept this answer for good would go round in circles after the next line.
    for address in ("/show/", "/show/feed/rss.xml"):
        assert guest.get(address)["Cache-Control"] == "max-age=0"
    rename(podcast, "show")
    assert guest.get("/show/feed/rss.xml").status_code == 200
    leads_to(guest, "/funk/feed/rss.xml", "/show/feed/rss.xml")


def test_two_podcasts_can_swap_their_names(podcast, guest, rename):
    other = Podcast(title="Zwei", slug="zwei", owner=podcast.owner)
    HomePage.objects.get().add_child(instance=other)
    for page, slug in ((other, "drei"), (podcast, "zwei"), (other, "show")):
        rename(page, slug)
    assert b"<title>Zwei</title>" in guest.get("/show/feed/rss.xml").content
    assert b"<title>Testfunk</title>" in guest.get("/zwei/feed/rss.xml").content
    leads_to(guest, "/drei/feed/rss.xml", "/show/feed/rss.xml")
    # Nothing goes round in circles where neither of them has a feed.
    for address in ("/show/feed/podcast/wav/rss.xml", "/zwei/eins/transcript/"):
        assert guest.get(address).status_code == 404
    for page in (podcast, other):
        page.refresh_from_db()
        page.unpublish()
    for address in ("/show/feed/rss.xml", "/zwei/feed/rss.xml"):
        assert guest.get(address).status_code == 404


def test_other_addresses_stay_unknown(podcast, guest, rename):
    rename(podcast, "funk")
    Redirect.objects.create(old_path="/elsewhere", redirect_link="https://example.org/")
    for address in ("/other/feed/rss.xml", "/elsewhere/feed/rss.xml", "/transcripts/vtt/99/", "/media/x.mp3"):
        assert guest.get(address).status_code == 404
    assert guest.post("/show/feed/rss.xml").status_code in {403, 404, 405}


# THE COMMAND
# ----------------------------------------------------------------------------
def addresses() -> list[dict[str, object]]:
    out = io.StringIO()
    call_command("feed_addresses", stdout=out)
    assert out.getvalue().count("\n") == 1
    return json.loads(out.getvalue())


def test_a_podcast_without_episodes_has_no_feed_yet():
    assert addresses() == [{"title": "Testfunk", "kind": "podcast", "feeds": []}]


def test_the_command_follows_a_new_name(podcast, episode, guest, rename):
    rename(podcast, "funk")
    blog = Blog(title="Notizen", slug="notizen", owner=podcast.owner)
    HomePage.objects.get().add_child(instance=blog)
    found = addresses()
    start = "https://podcast.example.com"
    assert found == [
        {
            "title": "Testfunk",
            "kind": "podcast",
            "feeds": [f"{start}/funk/feed/podcast/mp3/{kind}.xml" for kind in ("rss", "atom")],
        },
        {
            "title": "Notizen",
            "kind": "blog",
            "feeds": [f"{start}/notizen/feed/{kind}.xml" for kind in ("rss", "atom")],
        },
    ]
    for show in found:
        for address in show["feeds"]:
            assert guest.get(address.removeprefix(start)).status_code == 200


def test_the_command_leaves_out_what_is_not_public(podcast, episode):
    PageViewRestriction.objects.create(page=podcast, restriction_type="login")
    assert addresses() == []
    PageViewRestriction.objects.all().delete()
    podcast.unpublish()
    assert addresses() == []
