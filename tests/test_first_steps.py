"""The CMS leads a customer who has never seen it to the first episode."""

import pytest
from cast.models import Podcast

from hosting.episodes import PLAYER_ID, put_player

from .conftest import PASSWORD


@pytest.fixture
def editor(setup_instance, client):
    setup_instance()
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    client.post("/cms/login/", {"username": "redaktion", "password": PASSWORD})
    return client


def test_start_page_of_the_cms_leads_to_a_new_episode(editor):
    page = editor.get("/cms/")
    podcast = Podcast.objects.get()
    for address in (f"/cms/pages/{podcast.pk}/edit/", f"/cms/pages/add/cast/episode/{podcast.pk}/", podcast.full_url):
        assert f'href="{address}"' in page.text
        if address.startswith("/"):
            assert editor.get(address).status_code == 200


def test_first_steps_are_there_in_german(editor, settings):
    settings.LANGUAGE_CODE = "de"
    assert "Folge anlegen" in editor.get("/cms/", headers={"accept-language": "de"}).text


def test_new_episode_starts_with_a_text_and_one_choice_of_the_audio(editor):
    podcast = Podcast.objects.get()
    answer = editor.get(f"/cms/pages/add/cast/episode/{podcast.pk}/")
    page = answer.context["page"]
    (overview,) = page.body
    assert overview.block_type == "overview"
    assert [block.block_type for block in overview.value] == ["paragraph"]
    assert page.explicit == podcast.explicit == 2
    assert 'id="id_podcast_audio-chooser"' in answer.text  # opens the window with the upload
    # a blog post has no audio of its own
    assert not editor.get(f"/cms/pages/add/cast/post/{podcast.pk}/").context["page"].body


def test_publish_is_the_visible_button(editor):
    podcast = Podcast.objects.get()
    page = editor.get(f"/cms/pages/add/cast/episode/{podcast.pk}/").text
    assert page.index('name="action-publish"') < page.index("data-w-dropdown-target", page.index("<footer"))


def test_upload_asks_for_the_file_after_the_title(editor):
    form = editor.get("/cms/audio/audio/add/").context["form"]
    assert list(form.fields)[:2] == ["title", "mp3"]


def body(*blocks):
    return [{"type": "overview", "value": [{"type": kind, "value": value, "id": id} for kind, value, id in blocks]}]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (body(("paragraph", "", "1")), body(("paragraph", "", "1"), ("audio", 7, PLAYER_ID))),
        # The player follows another choice, also when a draft with a third one was saved in between.
        (body(("audio", 5, PLAYER_ID)), body(("audio", 7, PLAYER_ID))),
        (body(("audio", 6, "imported")), body(("audio", 7, "imported"))),
        # Another audio that somebody put into the text stays.
        (body(("audio", 5, "extra")), body(("audio", 5, "extra"))),
        ([], body(("audio", 7, PLAYER_ID))),
    ],
)
def test_player_follows_the_podcast_audio(before, after):
    put_player(before, 7, before=6)
    assert before == after


def test_podcast_page_has_a_title(setup_instance, client):
    setup_instance()
    page = client.get("/show/", headers={"host": "podcast.example.com", "x-forwarded-proto": "https"}).text
    assert "<title>Testfunk</title>" in page
