"""The CMS leads a customer who has never seen it to the first episode."""

import json
from uuid import uuid4

import pytest
from cast.models import Audio, Episode, Podcast
from django.core.files.base import ContentFile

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
        # An episode from before the fixed id: its form still holds the published audio.
        (body(("audio", 4, "old")), body(("audio", 7, PLAYER_ID))),
        (body(("audio", 6, "old")), body(("audio", 7, PLAYER_ID))),
        (body(("audio", 7, "old")), body(("audio", 7, PLAYER_ID))),
        # Another clip in the text stays and does not replace the player.
        (body(("audio", 5, "clip")), body(("audio", 5, "clip"), ("audio", 7, PLAYER_ID))),
        ([], body(("audio", 7, PLAYER_ID))),
    ],
)
def test_player_follows_the_podcast_audio(before, after):
    put_player(before, 7, before={6, 4})  # the newest draft has 6, the published episode 4
    assert before == after


def test_old_episode_keeps_one_player_after_drafts_with_another_audio(editor, silence):
    """Wagtail saves drafts by itself while the form stays open with the first audio."""
    podcast = Podcast.objects.get()
    old, new = (Audio.objects.create(title=title, mp3=ContentFile(silence, f"{title}.mp3")) for title in ("a", "b"))
    text = [{"type": "overview", "value": [{"type": "audio", "value": old.pk, "id": str(uuid4())}]}]
    episode = Episode(title="Alt", slug="alt", podcast_audio=old, body=json.dumps(text))
    podcast.add_child(instance=episode)
    episode.save_revision().publish()

    form_class = Episode.get_edit_handler().get_form_class()
    for _ in range(2):  # the draft, then the same form again
        page = Episode.objects.get().get_latest_revision_as_object()
        form = form_class(instance=page, parent_page=podcast)
        form.cleaned_data = {"podcast_audio": new, "body": Episode.objects.get().body}
        form.data = {}
        form._errors = {}
        page.body, page.podcast_audio = form.clean()["body"], new
        page.save_revision()
    (section,) = page.body.get_prep_value()
    assert [block["value"] for block in section["value"]] == [new.pk]


def test_podcast_page_has_a_title(setup_instance, client):
    setup_instance()
    page = client.get("/show/", headers={"host": "podcast.example.com", "x-forwarded-proto": "https"}).text
    assert "<title>Testfunk</title>" in page
