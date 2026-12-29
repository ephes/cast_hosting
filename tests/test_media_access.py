"""Files of drafts are for the editors, files of published pages for everybody."""

import io
import re
from datetime import timedelta

import pytest
from cast.models import (
    Audio,
    Contributor,
    Episode,
    HomePage,
    ItunesArtWork,
    Podcast,
    Post,
    Transcript,
    Video,
    VideoRendition,
)
from django.apps import apps
from django.conf import settings as site_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db.models import FileField
from django.test import Client
from django.utils import timezone
from PIL import Image as PillowImage
from wagtail.images import get_image_model
from wagtail.models import GroupPagePermission, PageViewRestriction, UploadedFile

from hosting.media_access import FILES, FOR_NOBODY, PUBLIC

HOST = {"HTTP_HOST": "podcast.example.com", "HTTP_X_FORWARDED_PROTO": "https"}
PRIVATE = "private, no-store"


@pytest.fixture(autouse=True)
def podcast(setup_instance, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    setup_instance()
    return Podcast.objects.get()


@pytest.fixture
def guest():
    return Client(**HOST)


@pytest.fixture
def owner():
    client = Client(**HOST)
    client.force_login(get_user_model().objects.get())
    return client


@pytest.fixture
def make_user():
    def make_user(name: str, *permissions) -> Client:
        """Somebody who may open the CMS, with these permissions for pages below the given page."""
        group = Group.objects.create(name=name)
        group.permissions.add(Permission.objects.get(codename="access_admin"))
        for page, codename in permissions:
            permission = Permission.objects.get(codename=codename, content_type__app_label="wagtailcore")
            GroupPagePermission.objects.create(group=group, page=page, permission=permission)
        user = get_user_model().objects.create_user(name)
        user.groups.add(group)
        client = Client(**HOST)
        client.force_login(user)
        return client

    return make_user


def make_audio(name: str = "folge.mp3") -> Audio:
    audio = Audio(title=name, duration=timedelta(seconds=1))
    audio.mp3.save(name, ContentFile(b"0123456789"), save=False)
    audio.save()
    return audio


def make_image(name: str = "bild.png"):
    content = io.BytesIO()
    PillowImage.new("RGB", (30, 30), "red").save(content, "PNG")
    return get_image_model().objects.create(title=name, file=ContentFile(content.getvalue(), name=name))


def make_episode(podcast, audio=None, *, title: str = "Folge", live: bool = False, **fields) -> Episode:
    episode = Episode(title=title, slug=title.lower(), podcast_audio=audio or make_audio(), live=live, **fields)
    podcast.add_child(instance=episode)
    episode.save_revision()
    return episode


def publish(page) -> None:
    page.get_latest_revision().publish()


def test_audio_is_public_exactly_as_long_as_its_episode(podcast, guest, owner):
    audio = make_audio()
    episode = make_episode(podcast, audio)
    address = audio.mp3.url
    assert guest.get(address).status_code == 404

    publish(episode)
    for client in (guest, owner):
        response = client.get(address)
        assert (response.status_code, b"".join(response)) == (200, b"0123456789")
        # As always, also for shared caches.
        assert not response.has_header("Cache-Control") and not response.has_header("Vary")
        assert not response.cookies
    assert guest.get(address, headers={"range": "bytes=2-3"}).status_code == 206

    episode.refresh_from_db()
    episode.unpublish()
    assert guest.get(address).status_code == 404
    assert owner.get(address).status_code == 200


def test_editor_hears_a_draft_in_parts(podcast, owner):
    address = make_episode(podcast).podcast_audio.mp3.url
    whole, part = owner.get(address), owner.get(address, headers={"range": "bytes=2-3"})
    assert (whole.status_code, b"".join(whole)) == (200, b"0123456789")
    assert (part.status_code, b"".join(part), part["Content-Range"]) == (206, b"23", "bytes 2-3/10")
    outside = owner.get(address, headers={"range": "bytes=99-"})
    unchanged = owner.get(address, headers={"if-modified-since": whole["Last-Modified"]})
    assert (outside.status_code, unchanged.status_code) == (416, 304)
    for response in (whole, part, outside, unchanged, owner.head(address)):
        assert response["Cache-Control"] == PRIVATE
        assert "Cookie" in response["Vary"]


def test_nobody_learns_or_keeps_that_a_file_is_not_public_yet(podcast, guest):
    drafted, missing = guest.get(make_episode(podcast).podcast_audio.mp3.url), guest.get("/media/cast_audio/keine.mp3")
    for response in (drafted, missing):
        assert (response.status_code, response["Cache-Control"]) == (404, PRIVATE)
    without_token = [re.sub("[0-9A-Za-z]{64}", "", response.text) for response in (drafted, missing)]
    assert without_token[0].replace("folge.mp3", "") == without_token[1].replace("keine.mp3", "")
    assert drafted.headers == missing.headers


def test_a_scheduled_episode_opens_with_its_publication(podcast, guest):
    episode = make_episode(podcast)
    address = episode.podcast_audio.mp3.url
    episode.go_live_at = timezone.now() + timedelta(hours=1)
    episode.save_revision().publish()
    call_command("publish_scheduled")
    assert guest.get(address).status_code == 404

    past = timezone.now() - timedelta(minutes=1)
    revision = episode.get_latest_revision()
    revision.approved_go_live_at, revision.content["go_live_at"] = past, past.isoformat()
    revision.save()
    call_command("publish_scheduled")
    assert guest.get(address).status_code == 200


def test_one_published_page_is_enough(podcast, guest):
    audio = make_audio()
    make_episode(podcast, audio, title="Entwurf")
    published = make_episode(podcast, audio, title="Fertig", live=True)
    assert guest.get(audio.mp3.url).status_code == 200
    published.delete()
    assert guest.get(audio.mp3.url).status_code == 404


def test_audio_in_the_text_of_a_post(podcast, guest):
    audio = make_audio()
    post = Post(title="Beitrag", slug="beitrag", live=False, body=[("overview", [("audio", audio)])])
    podcast.add_child(instance=post)
    post.save_revision()
    assert guest.get(audio.mp3.url).status_code == 404
    publish(post)
    assert guest.get(audio.mp3.url).status_code == 200


def test_new_audio_of_a_published_episode_waits_for_its_publication(podcast, guest, owner):
    """It is only in the revision, no page row has it."""
    old, new = make_audio("alt.mp3"), make_audio("neu.mp3")
    episode = make_episode(podcast, old, live=True)
    episode.podcast_audio = new
    revision = episode.save_revision()
    assert [guest.get(audio.mp3.url).status_code for audio in (old, new)] == [200, 404]
    assert owner.get(new.mp3.url)["Cache-Control"] == PRIVATE
    revision.publish()
    assert [guest.get(audio.mp3.url).status_code for audio in (old, new)] == [404, 200]


def test_logins_count_only_with_a_right_to_the_page_or_the_library(podcast, make_user):
    address = make_episode(podcast).podcast_audio.mp3.url
    assert make_user("nobody").get(address).status_code == 404
    # Without any right to audio in the CMS.
    assert make_user("editor", (podcast, "change_page")).get(address).status_code == 200

    audio = Audio.objects.get()
    uploader = make_user("uploader", (podcast, "add_page"))
    assert uploader.get(address).status_code == 404
    collection_rights = Group.objects.get(name="uploader").collection_permissions
    collection_rights.create(collection=audio.collection, permission=Permission.objects.get(codename="choose_audio"))
    assert uploader.get(address)["Cache-Control"] == PRIVATE


@pytest.mark.parametrize("place", ["podcast", "episode"])
def test_a_page_with_restrictions(podcast, guest, make_user, place):
    episode = make_episode(podcast, live=True)
    address = episode.podcast_audio.mp3.url
    page = podcast if place == "podcast" else episode
    PageViewRestriction.objects.create(page=page, restriction_type=PageViewRestriction.LOGIN)
    assert guest.get(address).status_code == 404
    response = make_user("listener").get(address)
    assert (response.status_code, response["Cache-Control"]) == (200, PRIVATE)


def test_an_alias_has_the_restrictions_of_its_source(podcast, guest, make_user):
    episode = make_episode(podcast, live=True)
    episode.create_alias(update_slug="alias")
    PageViewRestriction.objects.create(page=episode, restriction_type=PageViewRestriction.LOGIN)
    address = episode.podcast_audio.mp3.url
    assert guest.get(address).status_code == 404
    response = make_user("listener").get(address)
    assert (response.status_code, response["Cache-Control"]) == (200, PRIVATE)


def test_the_look_of_an_address_does_not_matter(podcast, guest):
    audio = make_audio()
    default_storage.save("somewhere/else.mp3", ContentFile(b"draft"))
    Audio.objects.filter(pk=audio.pk).update(m4a="somewhere/else.mp3")
    make_episode(podcast, audio)
    name = audio.mp3.name.removeprefix("cast_audio/")
    addresses = ["somewhere/else.mp3", f"cast_audio//{name}", f"/cast_audio/{name}", f"x/../cast_audio/{name}"]
    addresses += [f"../media/cast_audio/{name}", f"../../media/../media/cast_audio/{name}"]
    for address in addresses:
        assert guest.get(f"/media/{address}").status_code == 404, address


def test_transcripts_follow_their_audio(podcast, guest, owner):
    episode = make_episode(podcast)
    transcript = Transcript(audio=episode.podcast_audio)
    transcript.vtt.save("folge.vtt", ContentFile(b"WEBVTT\n\n00:00.000 --> 00:01.000\nHallo\n"))
    raw = transcript.vtt.url
    assert [guest.get(raw).status_code, owner.get(raw).status_code] == [404, 200]
    publish(episode)
    assert guest.get(raw).status_code == 200


def test_videos_follow_their_page(podcast, guest, owner):
    video = Video(title="Film")
    video.calc_poster = False
    video.original.save("film.mp4", ContentFile(b"video"), save=False)
    video.poster.save("film.png", ContentFile(b"poster"), save=False)
    video.save()
    converted = VideoRendition(video=video, source_name=video.original.name)
    converted.file.save("web.mp4", ContentFile(b"converted"))
    post = Post(title="Film", slug="film", live=False, body=[("overview", [("video", video)])])
    podcast.add_child(instance=post)
    post.save_revision()
    addresses = [video.original.url, video.poster.url, converted.file.url]
    assert [guest.get(address).status_code for address in addresses] == [404, 404, 404]
    assert [owner.get(address)["Cache-Control"] for address in addresses] == [PRIVATE, PRIVATE, PRIVATE]
    publish(post)
    assert [guest.get(address).status_code for address in addresses] == [200, 200, 200]

    PageViewRestriction.objects.create(page=post, restriction_type=PageViewRestriction.LOGIN)
    assert [guest.get(address).status_code for address in addresses] == [404, 404, 404]


def test_an_unfinished_upload_is_for_nobody(guest, owner):
    upload = UploadedFile.objects.create(file=ContentFile(b"picture", "strand.jpg"))
    assert [client.get(upload.file.url).status_code for client in (guest, owner)] == [404, 404]


def test_every_model_with_files_has_a_place():
    """A new file field of an update: decide in hosting/media_access.py who may load it."""
    known = {f"{model._meta.label_lower}.{name}" for model, names, _shown in FILES for name in names}
    for model in apps.get_models(include_auto_created=True):
        for field in model._meta.local_fields:
            if isinstance(field, FileField) and field.storage is default_storage:
                label = model._meta.label_lower
                assert label in PUBLIC | FOR_NOBODY or f"{label}.{field.name}" in known, f"{label}.{field.name}"


@pytest.mark.parametrize("use", ["cover", "text", "image", "gallery", "revision"])
def test_images_and_their_sizes_follow_their_page(podcast, guest, owner, use):
    image = make_image()
    addresses = [image.file.url, image.get_rendition("width-10").url]
    fields = {
        "cover": {"cover_image": image},
        "text": {"body": [("overview", [("paragraph", f'<embed embedtype="image" id="{image.pk}" format="left"/>')])]},
        "image": {"body": [("overview", [("image", image)])]},
        "gallery": {"body": [("overview", [("gallery", {"gallery": [{"image": image}], "layout": "default"})])]},
        "revision": {},
    }[use]
    episode = make_episode(podcast, **fields)
    if use == "revision":
        episode.cover_image = image
        episode.save_revision()
    assert [guest.get(address).status_code for address in addresses] == [404, 404]
    assert [owner.get(address)["Cache-Control"] for address in addresses] == [PRIVATE, PRIVATE]
    publish(episode)
    assert [guest.get(address).status_code for address in addresses] == [200, 200]


def test_a_gallery_on_the_start_page(podcast, guest):
    image, page = make_image(), HomePage.objects.get()
    page.body = [("gallery", [image])]
    revision = page.save_revision()
    assert guest.get(image.file.url).status_code == 404
    revision.publish()
    assert guest.get(image.file.url).status_code == 200


def test_other_pictures_stay_public(podcast, guest):
    avatar, page_cover = make_image("eva.png"), make_image("seite.png")
    Contributor.objects.create(display_name="Eva", slug="eva", avatar=avatar)
    podcast.cover_image = page_cover
    podcast.save_revision().publish()
    artwork = ItunesArtWork(original_width=30, original_height=30)
    artwork.original.save("cover.png", avatar.file, save=True)
    default_storage.save("avatar_images/konto.png", ContentFile(b"picture"))
    addresses = [avatar.file.url, avatar.get_rendition("width-10").url, page_cover.file.url]
    addresses += [artwork.original.url, artwork.get_feed_image_url(), "/media/avatar_images/konto.png"]
    for address in addresses:
        response = guest.get(address)
        assert response.status_code == 200, address
        assert not response.has_header("Cache-Control")


def test_number_of_queries_does_not_grow(podcast, guest, django_assert_max_num_queries):
    """The same picture and audio everywhere, and parts of the podcast behind a login."""
    image, audio = make_image(), make_audio()
    for number in range(12):
        episode = make_episode(podcast, audio, title=f"Folge-{number}", live=True, cover_image=image)
        if number < 10:
            PageViewRestriction.objects.create(page=episode, restriction_type=PageViewRestriction.LOGIN)
    rendition = image.get_rendition("width-10")
    guest.get(audio.mp3.url), guest.get(image.file.url)  # fill the register of the content types
    switch = 1  # whether the site is private
    for address, most in ((audio.mp3.url, 6), (rendition.url, 9), (image.file.url, 9)):
        with django_assert_max_num_queries(switch + most):
            assert guest.get(address, headers={"range": "bytes=0-1"}).status_code == 206

    Episode.objects.update(live=False)
    page = 5  # queries for the look of the answer, two of them for its footer
    for address, most in ((audio.mp3.url, 3 + page), (image.file.url, 6 + page)):
        with django_assert_max_num_queries(switch + most):
            assert guest.head(address).status_code == 404


def test_pages_in_memory_never_hold_a_file():
    assert "media" not in site_settings.GUESTCACHE["VIEWS"]
