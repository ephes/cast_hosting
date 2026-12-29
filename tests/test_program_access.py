"""A program with an access of its own writes drafts, and nothing else."""

import json
import re
import shutil
import subprocess
from datetime import timedelta
from zipfile import ZipFile

import pytest
from cast.api import urls as api_urls
from cast.models import Audio, Contributor, Episode, Podcast, Post, Transcript, Video
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection  # noqa: F401 - for a skipif
from django.test import Client
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from django.urls import URLPattern
from django.utils import timezone
from wagtail.images import get_image_model
from wagtail.models import APIToken, ModelLogEntry

from .test_media_access import HOST, make_audio, make_image, make_user  # noqa: F401 - a fixture

PAGE = "/cms/program-access/"
VTT = b"WEBVTT\n\n00:00.000 --> 00:01.000\n<v Eva>Hallo\n"
METHODS = ("get", "post", "put", "patch", "delete")


@pytest.fixture(autouse=True)
def podcast(setup_instance, settings, tmp_path):
    settings.DATA_DIR, settings.MEDIA_ROOT = tmp_path, tmp_path / "media"
    settings.CAST_MEDIA_UPLOAD_LOCK_DIR = str(tmp_path / "upload-locks")  # as config/settings.py derives it
    setup_instance()
    return Podcast.objects.get()


@pytest.fixture
def owner():
    return get_user_model().objects.get()


@pytest.fixture
def cms(owner):
    client = Client(**HOST)
    client.force_login(owner)
    return client


def client_with(value: str) -> Client:
    return Client(**HOST, HTTP_AUTHORIZATION=f"Token {value}")


@pytest.fixture
def program(owner):
    """The client of a program with an access of the customer."""
    _token, value = APIToken.create_token(user=owner, name="Pipeline")
    return client_with(value)


def send(client, method: str, address: str, data: dict | None = None):
    return getattr(client, method)(address, json.dumps(data or {}), content_type="application/json")


def new_draft(podcast) -> dict:
    return {"parent": {"id": podcast.pk}, "title": "Neu", "overview": [{"type": "paragraph", "value": "<p>Hallo</p>"}]}


def upload(client, method: str, address: str, **data):
    """A form with files; Django's test client only makes one of its own for POST."""
    return client.generic(method, address, encode_multipart(BOUNDARY, data), MULTIPART_CONTENT)


def make_episode(podcast, state: str = "draft", **fields) -> Episode:
    fields.setdefault("podcast_audio", make_audio())
    episode = Episode(title=f"Folge {state}", slug=f"folge-{state}", live=False, **fields)
    podcast.add_child(instance=episode)
    if state == "scheduled":
        episode.go_live_at = timezone.now() + timedelta(days=3)
    revision = episode.save_revision(clean=False)
    if state != "draft":
        revision.publish()
    episode.refresh_from_db()
    assert episode.live == (state == "published")
    return episode


# IN THE CMS
# ----------------------------------------------------------------------------
def test_from_the_menu_to_the_first_draft_and_to_the_end_of_the_access(cms, podcast, caplog):
    assert PAGE in cms.get("/cms/").text
    page = cms.get(PAGE)
    assert "Zugänge für Programme" in page.text and "Deine Programme" not in page.text
    assert 'name="user"' not in page.text  # with one account there is nothing to choose

    page = cms.post(PAGE, {"name": "Pipeline <b>"})
    value = re.search(r">(wagtail_\w+)</textarea>", page.text)[1]
    assert "Pipeline &lt;b&gt;" in page.text and "Pipeline <b>" not in page.text
    assert "https://podcast.example.com" in page.text and "no-store" in page["Cache-Control"]
    token = APIToken.objects.get()
    assert value not in str(token.__dict__)
    assert "noch nicht benutzt" in cms.get(PAGE).text

    program = client_with(value)
    answer = send(program, "post", "/api/editor/episodes/", new_draft(podcast))
    assert answer.status_code == 201, answer.text
    assert Episode.objects.get().live is False
    page = cms.get(PAGE)
    assert "zuletzt benutzt am" in page.text and value not in page.text and token.prefix not in page.text

    end = f"{PAGE}{token.pk}/revoke/"
    assert end in page.text and "Pipeline &lt;b&gt;" in cms.get(end).text
    assert program.get("/api/editor/parents/").status_code == 200  # looking at the question ends nothing
    page = cms.post(end, follow=True)
    assert "hat keinen Zugang mehr" in page.text and "Gesperrt am" in page.text
    assert end not in page.text and "Pipeline <b>" not in page.text
    assert program.get("/api/editor/parents/").status_code == 401
    assert cms.post(end).url == cms.get(end).url == PAGE  # a second tap on the button
    assert Episode.objects.count() == 1

    assert not ModelLogEntry.objects.filter(content_type__model="apitoken").exists()
    assert value not in caplog.text


def test_a_name_is_needed(cms):
    page = cms.post(PAGE, {"name": " "})
    assert page.status_code == 200 and "Dieses Feld ist zwingend erforderlich" in page.text
    assert not APIToken.objects.exists()


def test_the_last_use_is_not_written_with_every_request(program):
    program.get("/api/editor/parents/")
    first = APIToken.objects.get().last_used_at
    program.get("/api/editor/parents/")
    assert first is not None and APIToken.objects.get().last_used_at == first
    APIToken.objects.update(last_used_at=first - timedelta(minutes=2))
    program.get("/api/editor/parents/")
    assert APIToken.objects.get().last_used_at >= first


def test_the_customer_chooses_the_account(cms, podcast, make_user):  # noqa: F811
    make_user("helfer", (podcast, "add_page"))
    get_user_model().objects.create_user("weg", is_superuser=True, is_active=False)
    get_user_model().objects.create_user("leser")
    page = cms.get(PAGE)
    assert re.findall(r"<option[^>]*>([^<]+)<", page.text) == ["redaktion", "helfer"]
    helper = get_user_model().objects.get(username="helfer")
    page = cms.post(PAGE, {"name": "Pipeline", "user": helper.pk})
    assert APIToken.objects.get().user == helper
    assert "(helfer)" in cms.get(PAGE).text
    helper.is_active = False
    helper.save()
    assert "Konto abgeschaltet" in cms.get(PAGE).text


def test_others_have_no_say(podcast, owner, make_user):  # noqa: F811
    helper = make_user("helfer", (podcast, "add_page"))
    token, _value = APIToken.create_token(user=owner, name="Pipeline")
    end = f"{PAGE}{token.pk}/revoke/"
    assert PAGE not in helper.get("/cms/").text
    for address in (PAGE, end):
        for answer in (helper.get(address), helper.post(address, {"name": "x"})):
            assert answer.status_code == 302 and answer.url == "/cms/"
    assert "/cms/login/" in Client(**HOST).get(PAGE).url

    # Also with the right to have programs of their own.
    permission = Permission.objects.get(codename="add_apitoken")
    get_user_model().objects.get(username="helfer").user_permissions.add(permission)
    assert "Pipeline" not in helper.get(PAGE).text
    assert helper.post(PAGE, {"name": "Eigenes", "user": owner.pk}).status_code == 200
    own = APIToken.objects.get(name="Eigenes")
    assert own.user.username == "helfer"
    helper.post(f"{PAGE}{own.pk}/revoke/")
    own.refresh_from_db()
    assert own.revoked_at is not None
    helper.post(end)
    assert APIToken.objects.get(pk=token.pk).revoked_at is None


# WHO GETS IN
# ----------------------------------------------------------------------------
def test_refusals_are_all_the_same(owner, cms, caplog):
    token, value = APIToken.create_token(user=owner, name="Pipeline")
    assert client_with(value).get("/api/editor/parents/").status_code == 200
    unknown = APIToken.generate_token()
    headers = [f"Token {unknown}", "Token", "Token a b", f"Token {token.key_hash}", "Token \xff", "Token \x00"]
    gone, gone_value = APIToken.create_token(user=owner, name="Alt")
    gone.revoke()
    headers.append(f"Token {gone_value}")
    blocked = get_user_model().objects.create_user("weg", is_superuser=True, is_active=False)
    headers.append(f"Token {APIToken.create_token(user=blocked, name='Weg')[1]}")
    for header in headers:
        for client in (Client(**HOST), cms):  # a login does not help a program that got it wrong
            for method, address in (("get", "/api/editor/parents/"), ("post", "/api/editor/episodes/")):
                answer = getattr(client, method)(address, HTTP_AUTHORIZATION=header)
                assert answer.status_code == 401 and answer["WWW-Authenticate"] == "Token", header
                expected = {"code": "invalid_token", "detail": "This access is unknown or has been revoked."}
                assert answer.json() == expected
    assert Client(**HOST).get("/api/editor/parents/").status_code == 401
    assert "wagtail_" not in caplog.text

    owner.is_active = False
    owner.save()
    assert client_with(value).get("/api/editor/parents/").status_code == 401


def test_the_rights_of_the_account_count_too(podcast, make_user):  # noqa: F811
    make_user("helfer", (podcast, "add_page"))
    make_user("gast")
    get_user_model().objects.create_user("leser")
    foreign = make_episode(podcast)
    draft = new_draft(podcast)
    expected = {"helfer": (201, 403), "gast": (403, 403), "leser": (403, 403)}
    for name, (create, change) in expected.items():
        _token, value = APIToken.create_token(user=get_user_model().objects.get(username=name), name=name)
        client = client_with(value)
        assert send(client, "post", "/api/editor/episodes/", draft).status_code == create, name
        address = f"/api/editor/episodes/{foreign.pk}/"
        change_title = {"title": "x", "base_revision_id": foreign.latest_revision_id}
        assert send(client, "patch", address, change_title).status_code == change, name
        assert upload(client, "POST", "/api/editor/media/images/", title="x").status_code == 403, name


def test_a_login_in_the_cms_is_not_limited_by_it(cms, program, podcast, owner):
    published, other = make_episode(podcast, "published"), make_episode(podcast)
    data = {"title": "Besser", "base_revision_id": published.latest_revision_id}
    address = f"/api/editor/episodes/{published.pk}/"
    # With both, the access of the program decides.
    both = program.defaults["HTTP_AUTHORIZATION"]
    answer = cms.patch(address, json.dumps(data), content_type="application/json", HTTP_AUTHORIZATION=both)
    assert (answer.status_code, answer.json()["code"]) == (409, "published_post")
    publish = f"/api/editor/episodes/{other.pk}/publish/"
    assert cms.post(publish, HTTP_AUTHORIZATION=both).json()["code"] == "insufficient_scope"
    assert send(cms, "patch", address, data).status_code == 200


# EVERY WAY TO WRITE IN THE EDITOR API
# ----------------------------------------------------------------------------
def everything(podcast) -> str:
    """What a change of the site would change, but not what an additional draft adds."""
    pages = [
        [p.pk, p.title, p.slug, p.live, str(p.go_live_at), p.has_unpublished_changes, p.latest_revision_id]
        for p in Post.objects.order_by("pk")
    ]
    audios = [
        [a.pk, a.title, a.mp3.name, a.m4a.name, a.chapters_as_text, a.transcript_diarization_mode]
        for a in Audio.objects.order_by("pk")
    ]
    others = [list(model.objects.order_by("pk").values()) for model in (Transcript, get_image_model(), Video)]
    return repr([pages, audios, others])


def write_page(kind: str):
    def write(program, page):
        data = {"title": "Anders", "base_revision_id": page.latest_revision_id}
        return send(program, "patch", f"/api/editor/{kind}/{page.pk}/", data)

    return write


def source_of(program, audio: int) -> dict:
    """What a program remembers of the recording from which it makes chapters and a transcript."""
    answer = program.get(f"/api/editor/media/audios/{audio}/").json()
    return {"audio": answer["id"], "base_files_revision": answer["files_revision"]}


def write_transcript(program, page, source: dict | None = None):
    data = {"transcript": SimpleUploadedFile("t.vtt", VTT), "base_revision": ""}
    data |= source or source_of(program, page.podcast_audio_id)
    return upload(program, "PUT", f"/api/editor/episodes/{page.pk}/transcript/", **data)


def order_transcript(program, page):
    return send(program, "post", f"/api/editor/episodes/{page.pk}/transcript/")


def change_audio(program, page):
    data = {"title": "Anders", "chaptermarks": "00:00:00 Neu"}
    return send(program, "patch", f"/api/editor/media/audios/{page.podcast_audio_id}/", data)


def publish(kind: str):
    return lambda program, page: send(program, "post", f"/api/editor/{kind}/{page.pk}/publish/")


# The routes with their methods that change something which is there. The answer for a draft is the second value.
CHANGES = {
    ("editor_post_detail", "patch"): (write_page("posts"), 200),
    ("editor_episode_detail", "patch"): (write_page("episodes"), 200),
    ("editor_media_audio_detail", "patch"): (change_audio, 200),
    ("editor_episode_transcript", "put"): (write_transcript, 201),
    # 409 because the tests have no Voxhelm; its code tells it from a refusal
    ("editor_episode_transcript", "post"): (order_transcript, "voxhelm_not_configured"),
}
PUBLISH = {
    ("editor_post_publish", "post"): publish("posts"),
    ("editor_episode_publish", "post"): publish("episodes"),
}
# These only add something that no page shows yet.
ADDITIONS = {
    ("editor_post_create", "post"),
    ("editor_episode_create", "post"),
    ("editor_contributors", "post"),
    ("editor_media_images", "post"),
    ("editor_media_audios", "post"),
    ("editor_media_videos", "post"),
}


def api_routes() -> list[URLPattern]:
    return [route for route in api_urls.urlpatterns if isinstance(route, URLPattern)]


def test_every_way_to_write_is_known():
    """An update of django-cast with a new one ends here: it needs a place in the tables above."""
    found = {
        (route.name, method)
        for route in api_routes()
        if str(route.pattern).startswith("editor/")
        for method in METHODS[1:]
        if hasattr(route.callback.view_class, method)
    }
    assert found == set(CHANGES) | set(PUBLISH) | ADDITIONS


@pytest.mark.parametrize("way", CHANGES, ids="-".join)
def test_drafts_can_be_changed(program, podcast, way):
    write, expected = CHANGES[way]
    answer = write(program, make_episode(podcast))
    assert expected in (answer.status_code, answer.json().get("code")), answer.text


def test_a_transcript_never_ends_up_at_another_recording(program, podcast):
    page = make_episode(podcast)
    source = source_of(program, page.podcast_audio_id)
    assert write_transcript(program, page, source).status_code == 201
    assert write_transcript(program, page, source).json()["changed"] is False  # after a lost answer
    page.podcast_audio = make_audio("andere.mp3")
    page.save_revision(clean=False)
    answer = write_transcript(program, page, source)
    assert (answer.status_code, answer.json()["code"]) == (409, "audio_changed")
    assert Transcript.objects.get().audio_id == source["audio"]


def test_nothing_made_from_a_replaced_file_is_taken(program, podcast):
    page = make_episode(podcast)
    source = source_of(program, page.podcast_audio_id)
    audio = page.podcast_audio
    audio.mp3 = ContentFile(b"another cut", "neu.mp3")
    audio.save(duration=False)
    chapters = {"chaptermarks": "00:00:00 Alt", "base_files_revision": source["base_files_revision"]}
    answers = [
        write_transcript(program, page, source),
        send(program, "patch", f"/api/editor/media/audios/{audio.pk}/", chapters),
    ]
    assert [(answer.status_code, answer.json()["code"]) for answer in answers] == [(409, "audio_changed")] * 2
    assert not Transcript.objects.exists() and not audio.chaptermarks.exists()


@pytest.mark.parametrize("state", ["published", "scheduled"])
@pytest.mark.parametrize("way", CHANGES, ids="-".join)
def test_what_is_online_or_planned_cannot(program, podcast, way, state):
    page = make_episode(podcast, state)
    before = everything(podcast)
    answer = CHANGES[way][0](program, page)
    assert (answer.status_code, answer.json()["code"]) == (409, f"{state}_post")
    assert everything(podcast) == before


@pytest.mark.parametrize("state", ["published", "scheduled"])
@pytest.mark.parametrize("write", [change_audio, write_transcript, order_transcript])
@pytest.mark.parametrize("use", ["episode", "post"])
def test_not_even_over_a_draft_that_shares_the_audio(program, podcast, state, write, use):
    audio = make_audio()
    draft = make_episode(podcast, podcast_audio=audio)
    if use == "episode":
        make_episode(podcast, state, podcast_audio=audio)
    else:
        body = [("overview", [("audio", audio)])]
        post = Post(title="Beitrag", slug="beitrag", live=False, body=body)
        podcast.add_child(instance=post)
        if state == "scheduled":
            post.go_live_at = timezone.now() + timedelta(days=3)
        post.save_revision(clean=False).publish()
    before = everything(podcast)
    answer = write(program, draft)
    assert (answer.status_code, answer.json()["code"]) == (409, f"{state}_post")
    assert everything(podcast) == before


@pytest.mark.parametrize("state", ["draft", "published", "scheduled"])
@pytest.mark.parametrize("way", PUBLISH, ids="-".join)
def test_nothing_gets_published(program, podcast, way, state):
    page = make_episode(podcast, state)
    before = everything(podcast)
    answer = PUBLISH[way](program, page)
    assert (answer.status_code, answer.json()["code"]) == (403, "insufficient_scope")
    assert everything(podcast) == before


@pytest.mark.parametrize("kind", ["posts", "episodes"])
def test_a_new_draft_stays_one(program, podcast, kind):
    draft = new_draft(podcast)
    assert send(program, "post", f"/api/editor/{kind}/", draft).status_code == 201
    [page] = Post.objects.all()
    # Words with which somebody could try it, when it is made and later
    later = (timezone.now() + timedelta(minutes=1)).isoformat()
    tries = [{"publish": True}, {"live": True}, {"status": "live"}, {"go_live_at": later}]
    tries += [{"approved_go_live_at": later}, {"action-publish": "1"}, {"scope": "publish"}]
    for number, more in enumerate(tries):
        send(program, "post", f"/api/editor/{kind}/", draft | {"title": f"Neu {number}"} | more)
        page.refresh_from_db()
        change = {"title": f"Neu {number}", "base_revision_id": page.latest_revision_id}
        send(program, "patch", f"/api/editor/{kind}/{page.pk}/", change | more)
    for page in Post.objects.all():
        assert page.live is False and page.first_published_at is None and page.go_live_at is None
        assert page.latest_revision.as_object().go_live_at is None
        assert not page.revisions.exclude(approved_go_live_at=None).exists()


def test_new_media_and_people_change_nothing_that_is_there(program, podcast, silence):
    make_episode(podcast, "published")
    Contributor.objects.create(display_name="Eva", slug="eva")
    picture = make_image().file
    before = Audio.objects.get().mp3.name, list(Post.objects.values_list("title", "latest_revision_id"))
    media = "/api/editor/media/"
    file = SimpleUploadedFile("folge.mp3", silence, "audio/mpeg")
    assert upload(program, "POST", f"{media}audios/", title="Neu", mp3=file).status_code == 201
    file = SimpleUploadedFile("bild.png", picture.read(), "image/png")
    assert upload(program, "POST", f"{media}images/", title="Neu", file=file).status_code == 201
    file = SimpleUploadedFile("film.mp4", b"no video", "video/mp4")
    assert upload(program, "POST", f"{media}videos/", title="Neu", original=file).status_code in {201, 400, 422}
    person = {"display_name": "Mallory", "slug": "eva"}
    assert send(program, "post", "/api/editor/contributors/", person).status_code == 200
    assert Contributor.objects.get().display_name == "Eva"
    person["slug"] = "mallory"
    assert send(program, "post", "/api/editor/contributors/", person).status_code == 201
    first = Audio.objects.order_by("pk").first()
    assert before == (first.mp3.name, list(Post.objects.values_list("title", "latest_revision_id")))


# Only one field for a file in the CMS, but the API takes each format.
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_all_formats_reach_the_same_audio_one_by_one(program, settings, tmp_path):
    assert settings.CAST_AUDIO_UPLOAD_SINGLE_FILE is True
    codecs = {
        "mp3": ("mp3", "libmp3lame", "audio/mpeg"),
        "m4a": ("m4a", "aac", "audio/mp4"),
        "oga": ("ogg", "vorbis", "audio/ogg"),
        "opus": ("opus", "libopus", "audio/ogg"),
    }
    address, chapters = "/api/editor/media/audios/", "00:00:00.500000 Anfang"
    for number, (field, (ending, codec, kind)) in enumerate(codecs.items()):
        path = tmp_path / f"folge.{ending}"
        source = ("-f", "lavfi", "-i", "sine=duration=2:sample_rate=48000", "-ac", "2")
        subprocess.run(
            ["ffmpeg", "-v", "error", *source, "-c:a", codec, "-strict", "-2", path], check=True, timeout=60
        )
        file = {field: SimpleUploadedFile(path.name, path.read_bytes(), kind)}
        if number == 0:
            answer = upload(program, "POST", address, title="Folge", chaptermarks=chapters, **file)
            assert answer.status_code == 201, answer.text
            address += f"{answer.json()['id']}/"
        else:
            answer = upload(program, "PATCH", address, **file)
            assert answer.status_code == 200, answer.text
    audio = Audio.objects.get()
    assert all(getattr(audio, field).size > 1000 for field in codecs)
    assert audio.title == "Folge" and audio.chapters_as_text == chapters
    assert set(answer.json()["file_formats"].split()) == set(codecs)


# EVERYWHERE ELSE
# ----------------------------------------------------------------------------
def test_the_access_means_nothing_outside_of_the_editor_api(program, podcast, owner):
    """The same answers as for a guest, for every address of the API and for the CMS."""
    episode = make_episode(podcast)
    audio, image = episode.podcast_audio, make_image()
    audio.user = owner
    audio.save()
    video = Video(user=owner, title="Film", original=ContentFile(b"video", "film.mp4"))
    video.save(poster=False)
    numbers = {"editor": 0, "audio": audio.pk, "video": video.pk, "facet": podcast.pk, "search": podcast.pk}
    addresses = ["/api/wagtail/pages/", f"/api/wagtail/pages/{episode.pk}/", "/api/wagtail/images/"]
    for route in api_routes():
        pattern = str(route.pattern)
        if pattern.startswith("editor/"):
            continue
        pattern = pattern.removeprefix("^").replace("(?:post/(?P<post_id>\\d+)/)?$", "").replace("/?$", "/")
        number = next((str(pk) for name, pk in numbers.items() if pattern.startswith(name)), "1")
        addresses.append("/api/" + pattern.replace(r"(?P<pk>\d+)", number).replace("<int:pk>", number))
    assert f"/api/audios/{audio.pk}/" in addresses and f"/api/videos/{video.pk}/" in addresses
    assert "/api/upload_video/" in addresses and len(addresses) > 12
    addresses += [
        "/cms/",
        PAGE,
        f"/cms/pages/{episode.pk}/edit/",
        f"/cms/pages/{episode.pk}/view_draft/",
        f"/cms/audio/delete/{audio.pk}/",
        f"/cms/images/{image.pk}/delete/",
        "/admin/",
        audio.mp3.url,
        episode.url,
        "/health/",
    ]
    guest = Client(**HOST)
    kept = everything(podcast)
    refused = 0
    for address in addresses:
        for method in METHODS:
            answers = [getattr(client, method)(address) for client in (guest, program)]
            assert answers[0].status_code == answers[1].status_code, (method, address)
            assert answers[0].get("Location") == answers[1].get("Location"), (method, address)
            refused += answers[1].status_code == 403
    assert refused >= 10
    assert APIToken.objects.get().last_used_at is None
    assert everything(podcast) == kept
    for address in (f"/api/audios/{audio.pk}/", f"/api/videos/{video.pk}/", f"/api//editor/../audios/{audio.pk}/"):
        assert program.delete(address).status_code in {403, 404}
    assert Audio.objects.filter(pk=audio.pk).exists() and Video.objects.filter(pk=video.pk).exists()


# On PostgreSQL the export needs a transaction of its own.
@pytest.mark.skipif("connection.vendor != 'sqlite'")
def test_the_site_package_knows_nothing_of_it(cms, tmp_path):
    page = cms.post(PAGE, {"name": "Geheimprogramm"})
    value = re.search(r">(wagtail_\w+)</textarea>", page.text)[1]
    cms.post(f"{PAGE}{APIToken.objects.get().pk}/revoke/")
    # Wagtail's own command writes a line into the history, with the name and the first characters.
    call_command("api_tokens", "create", user="redaktion", name="Geheimprogramm")
    assert ModelLogEntry.objects.filter(label__contains="Geheimprogramm").exists()
    package = tmp_path / "site.zip"
    call_command("export_site", package)
    with ZipFile(package) as files:
        contents = b"".join(files.read(name) for name in files.namelist())
    secrets = [value, "Geheimprogramm"]
    for token in APIToken.objects.all():
        secrets += [token.key_hash, token.prefix]
    for secret in secrets:
        assert secret.encode() not in contents, secret
