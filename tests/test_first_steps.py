"""The CMS leads a customer who has never seen it to the first episode."""

import pytest
from cast.models import Podcast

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
    for address in ("/cms/audio/audio/add/", f"/cms/pages/add/cast/episode/{podcast.pk}/", podcast.full_url):
        assert f'href="{address}"' in page.text
        if address.startswith("/"):
            assert editor.get(address).status_code == 200


def test_first_steps_are_there_in_german(editor, settings):
    settings.LANGUAGE_CODE = "de"
    assert "Folge anlegen" in editor.get("/cms/", headers={"accept-language": "de"}).text


def test_new_episode_starts_with_a_text_and_a_player(editor):
    podcast = Podcast.objects.get()
    page = editor.get(f"/cms/pages/add/cast/episode/{podcast.pk}/").context["page"]
    (overview,) = page.body
    assert overview.block_type == "overview"
    assert [block.block_type for block in overview.value] == ["paragraph", "audio"]
    # a blog post has no audio of its own
    assert not editor.get(f"/cms/pages/add/cast/post/{podcast.pk}/").context["page"].body


@pytest.mark.parametrize("theme", ["bootstrap5", "plain"])
def test_podcast_page_fits_on_a_phone_and_has_a_title(setup_instance, client, theme):
    setup_instance(theme=theme)
    page = client.get("/show/", headers={"host": "podcast.example.com", "x-forwarded-proto": "https"}).text
    assert ".cast-player__transport .cast-player__shortcuts-btn { display: none; }" in page
    if theme == "bootstrap5":  # django-cast's plain list only shows the title for search engines
        assert "<title>Testfunk</title>" in page
