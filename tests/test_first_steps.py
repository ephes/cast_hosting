"""The CMS leads a customer who has never seen it to the first episode."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from cast.models import Audio, Episode, ItunesArtWork, Podcast
from django.contrib.auth.models import Group
from django.contrib.staticfiles import finders
from django.core.files.base import ContentFile
from wagtail.admin.menu import admin_menu, reports_menu, settings_menu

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


def steps(page) -> dict[str, bool]:
    found = re.findall(r'href="([^"]+)">([^<]+)</a>\s*<span>(erledigt|fehlt noch)</span>', page.text)
    return {label: (state == "erledigt", address) for address, label, state in found}


def test_checklist_for_the_podcast_apps(editor, silence):
    podcast = Podcast.objects.get()
    edit = f"/cms/pages/{podcast.pk}/edit/"
    form = editor.get(edit).text
    found = steps(editor.get("/cms/"))
    assert list(found) == ["Cover", "Kategorie", "Beschreibung", "E-Mail-Adresse", "Erste Folge, veröffentlicht"]
    assert not any(done for done, _address in found.values())
    for _done, address in list(found.values())[:4]:
        path, _, field = address.partition("#")
        assert path == edit and f'id="{field}"' in form  # the link leads to the field

    # What is only a draft is not in the feed yet.
    cover = ItunesArtWork(original_width=3000, original_height=3000)
    cover.original.save("cover.png", ContentFile(b"picture"), save=True)
    podcast.itunes_artwork = cover
    podcast.itunes_categories = json.dumps({"Technology": []})
    podcast.description, podcast.email = "<p>Über Technik</p>", "eva@example.com"
    revision = podcast.save_revision()
    page = editor.get("/cms/")
    assert not any(done for done, _address in steps(page).values())
    assert "noch nicht veröffentlicht" in page.text
    revision.publish()

    audio = Audio.objects.create(title="Folge 1", m4a=ContentFile(silence, "folge.m4a"))
    episode = Episode(title="Folge 1", slug="folge-1", podcast_audio=audio, live=False)
    podcast.add_child(instance=episode)
    page = editor.get("/cms/")
    assert [done for done, _address in steps(page).values()] == [True, True, True, True, False]
    assert steps(page)["Erste Folge, veröffentlicht"][1] == f"/cms/pages/{episode.pk}/edit/"
    assert "rss.xml" not in page.text

    episode.save_revision(clean=False).publish()
    page = editor.get("/cms/")
    assert not steps(page)
    address = "https://podcast.example.com/show/feed/podcast/mp3/rss.xml"
    assert f'value="{address}"' in page.text and "eva@example.com" in page.text
    assert "https://podcastsconnect.apple.com/" in page.text and "https://creators.spotify.com/" in page.text
    assert editor.get(address).status_code == 200


def test_way_back_to_the_account(editor, settings):
    assert "Zurück zu deinem Konto" not in editor.get("/cms/").text
    settings.ACCOUNT_URL = "https://hosting.example.com/podcasts/7/"
    assert 'href="https://hosting.example.com/podcasts/7/"' in editor.get("/cms/").text


def test_first_steps_are_there_in_german(editor, settings):
    settings.LANGUAGE_CODE = "de"
    assert "Folge anlegen" in editor.get("/cms/", headers={"accept-language": "de"}).text


def test_a_click_on_publish_waits_for_the_autosave(editor):
    page = editor.get(f"/cms/pages/add/cast/episode/{Podcast.objects.get().pk}/").text
    assert 'src="/static/hosting/autosave.js"' in page
    # What the script holds on to.
    assert "data-edit-form" in page and "w-autosave:success" in page
    draftail = Path(finders.find("wagtailadmin/js/draftail.js")).read_text()
    assert "Draftail-Editor" in draftail and "stateSaveInterval:250" in draftail


# A page with a form and as much of the browser as autosave.js needs. It prints what was submitted and when.
BROWSER = """
const log = [], start = Date.now(), at = () => (Date.now() - start < 200 ? "at once" : "later");
const form = {
  matches: () => true,
  querySelector: (selector) => (process.argv[2] === "text" && selector === ".Draftail-Editor" ? {} : null),
  requestSubmit(button) { submit(button); },
};
const document = globalThis.document = new EventTarget();
const send = (type, more = {}) => {
  const event = Object.assign(new Event(type, { cancelable: true }), more);
  document.dispatchEvent(event);
  return event;
};
function submit(submitter) {
  const event = new Event("submit", { cancelable: true });
  Object.defineProperty(event, "target", { value: form });
  event.submitter = submitter;
  document.dispatchEvent(event);
  if (!event.defaultPrevented) log.push(`${submitter.name} ${at()}${submitter.disabled ? " disabled" : ""}`);
}
const publish = { name: "publish" }, draft = { name: "draft" };
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize(
    ("page", "actions", "submitted"),
    [
        # The text editor still holds what was typed last.
        ("text", "submit(draft);", ["draft later"]),
        ("text", "submit(publish); submit(publish);", ["publish later"]),
        ("text", "submit(draft); setTimeout(() => submit(draft), 400);", ["draft later", "draft later"]),
        # Wagtail disables the button, and it stays so while the server works.
        (
            "text",
            "submit(publish); publish.disabled = true; setTimeout(() => log.push(publish.disabled), 500);",
            ["publish later", True],
        ),
        # Its text starts an autosave while the click waits.
        ("text", "submit(publish); send('w-autosave:save'); send('w-autosave:success');", ["publish later"]),
        ("text", "send('w-autosave:save'); submit(publish);", []),
        ("text", "send('w-autosave:save'); submit(publish); setTimeout(() => send('w-autosave:error'), 400);",
         ["publish later"]),
        ("no text", "submit(draft);", ["draft at once"]),
        ("no text", "send('w-autosave:save'); submit(draft); send('w-autosave:success');", ["draft at once"]),
    ],
)  # fmt: skip
def test_saving_waits_for_the_text_and_the_autosave(tmp_path, page, actions, submitted):
    script = Path(finders.find("hosting/autosave.js")).read_text()
    test = tmp_path / "test.cjs"
    test.write_text(f"{BROWSER}\n{script}\n{actions}\nsetTimeout(() => console.log(JSON.stringify(log)), 900);")
    done = subprocess.run(["node", test, page], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == submitted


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
    assert 'name="action-submit"' not in page


def test_who_may_not_publish_can_still_ask_for_it(editor, django_user_model):
    helper = django_user_model.objects.create_user("hilfe", password=PASSWORD)
    helper.groups.add(Group.objects.get(name="Editors"))
    editor.force_login(helper)
    page = editor.get(f"/cms/pages/add/cast/episode/{Podcast.objects.get().pk}/").text
    assert 'name="action-submit"' in page and 'name="action-publish"' not in page


def test_upload_asks_for_the_file_after_the_title(editor):
    form = editor.get("/cms/audio/audio/add/").context["form"]
    assert list(form.fields)[:2] == ["title", "file"]


def test_an_audio_needs_a_file(editor, silence):
    """Without one the episode would go online, but nobody could hear it and no feed would have it."""

    def upload(**files):
        address, prefix = "/cms/audio/audio/chooser/upload/", "media-chooser-upload-"
        data = {"title": "Ton", **files}
        return editor.post(address, {prefix + name: value for name, value in data.items()}).json()

    answer = upload()
    assert answer["step"] == "chooser" and "Wähle die Datei mit deinem Audio aus." in answer["html"]
    # A file that is refused has only its own error.
    refused = upload(file=ContentFile(b"text", "ton.mp3"))
    assert refused["step"] == "chooser" and "Wähle die Datei" not in refused["html"]
    assert not Audio.objects.exists()
    assert upload(file=ContentFile(silence, "ton.mp3"))["step"] == "audio_chosen"

    # The file that is there is enough to change the title.
    audio = Audio.objects.get()
    assert editor.post(f"/cms/audio/audio/edit/{audio.pk}/", {"title": "Neuer Titel"}).status_code == 302
    audio.refresh_from_db()
    assert audio.title == "Neuer Titel" and audio.mp3
    # Taking the only file away is no way around it.
    without = editor.post(f"/cms/audio/audio/edit/{audio.pk}/", {"title": "Ohne", "mp3-clear": "on"})
    assert "Wähle die Datei mit deinem Audio aus." in without.text


def body(*blocks):
    return [{"type": "overview", "value": [{"type": kind, "value": value, "id": id} for kind, value, id in blocks]}]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (body(("paragraph", "", "1")), body(("paragraph", "", "1"), ("audio", 7, PLAYER_ID))),
        (body(("audio", 5, PLAYER_ID)), body(("audio", 7, PLAYER_ID))),
        (body(("audio", 7, "old")), body(("audio", 7, PLAYER_ID))),
        # Another clip in the text stays and does not replace the player.
        (body(("audio", 5, "clip")), body(("audio", 5, "clip"), ("audio", 7, PLAYER_ID))),
        (body(("audio", 7, "clip"), ("audio", 5, PLAYER_ID)), body(("audio", 7, "clip"), ("audio", 7, PLAYER_ID))),
        ([], body(("audio", 7, PLAYER_ID))),
    ],
)
def test_player_follows_the_podcast_audio(before, after):
    put_player(before, 7)
    assert before == after


def test_form_of_an_older_episode_knows_its_player(editor, silence):
    """Its open form sends the id back, whatever drafts Wagtail has saved by itself since."""
    published, draft = (Audio.objects.create(title=name, mp3=ContentFile(silence, f"{name}.mp3")) for name in "ab")
    episode = Episode(title="Alt", slug="alt", podcast_audio=published, body=json.dumps(old_body(published)))
    Podcast.objects.get().add_child(instance=episode)
    episode.save_revision().publish()
    episode.podcast_audio, episode.body = draft, json.dumps(old_body(draft))
    episode.save_revision()

    form = editor.get(f"/cms/pages/{episode.pk}/edit/").context["form"]
    (section,) = form["body"].value().get_prep_value()
    assert [(block["value"], block["id"]) for block in section["value"]] == [(draft.pk, PLAYER_ID)]


def old_body(audio):
    return body(("audio", audio.pk, str(uuid4())))


def test_podcast_page_has_a_title(setup_instance, client):
    setup_instance()
    page = client.get("/show/", headers={"host": "podcast.example.com", "x-forwarded-proto": "https"}).text
    assert "<title>Testfunk</title>" in page


def test_menu_shows_what_an_episode_needs_and_keeps_the_rest(editor):
    request = editor.get("/cms/").wsgi_request
    before = [item.name for item in admin_menu.registered_menu_items if item.is_shown(request)]
    items = {item.name: item for item in admin_menu.menu_items_for_request(request)}
    assert set(items) == {"explorer", "photos", "images", "audio", "settings", "more"}
    assert editor.get(items["photos"].url).status_code == 200
    more = [item.name for item in items["more"].menu.menu_items_for_request(request)]
    assert {"transcript", "snippets", "reports", "help", "contributors"} <= set(more)
    assert sorted(before) == sorted([*items.keys() - {"more"}, *more])


def test_technical_settings_are_not_in_the_menu(editor):
    request = editor.get("/cms/").wsgi_request
    names = {item.url for item in settings_menu.menu_items_for_request(request)}
    assert {url.split("/")[-2] for url in names} >= {"users", "templatebasedirectory", "newslettersettings"}
    for hidden in ("workflows", "groups", "sites", "voxhelm"):
        assert not [url for url in names if hidden in url]
    assert not [item.url for item in reports_menu.menu_items_for_request(request) if "workflow" in item.url]


def test_cover_and_categories_need_no_json(editor):
    podcast = Podcast.objects.get()
    page = editor.get(f"/cms/pages/{podcast.pk}/edit/").text
    assert "/cms/cast/artwork-chooser/" in page
    assert page.index('id="id_itunes_artwork"') < page.index('id="id_itunes_categories_0"')
    # shown right away, not in the collapsed settings
    assert page.index('id="id_itunes_categories_0"') < page.index('id="id_keywords"')
    assert page.count('name="itunes_categories"') == 2
