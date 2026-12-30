"""Photos and videos by Mediahelm: the site only queues them, and short runs of ``run_conversions`` do the rest."""

import io
import re
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from cast.models import Episode, Podcast, Video, VideoRendition
from cast.models.conversion_job import ConversionJob
from cast.video_tasks import queue_conversion
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.utils import timezone
from django_tasks_db.management.commands.db_worker import Worker
from django_tasks_db.models import DBTaskResult
from PIL import Image as Picture
from wagtail.images.models import Image, Rendition

from hosting.management.commands import run_conversions

from .fake_mediahelm import FILM, KEY, FakeMediahelm
from .test_media_access import make_audio

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@pytest.fixture
def mediahelm(settings, tmp_path, monkeypatch):
    fake = FakeMediahelm()
    settings.CAST_MEDIAHELM_API_BASE = fake.url
    settings.CAST_MEDIAHELM_API_KEY = KEY
    settings.CAST_RENDITION_TASK_BACKEND = "cast_conversions"
    settings.DATA_DIR = tmp_path
    settings.MEDIA_ROOT = str(tmp_path / "media")
    monkeypatch.setattr(run_conversions.tempfile, "tempdir", None)
    monkeypatch.setattr(run_conversions.time, "sleep", lambda seconds: let_time_pass(seconds=seconds + 0.01))
    monkeypatch.setattr(Worker, "configure_signals", lambda worker: None)
    yield fake
    fake.close()


@pytest.fixture
def guest(setup_instance) -> Client:
    setup_instance()
    return Client(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")


def let_time_pass(**time) -> None:
    for row in DBTaskResult.objects.filter(run_after__year__lt=9000):
        DBTaskResult.objects.filter(pk=row.pk).update(run_after=row.run_after - timedelta(**time))
    for job in ConversionJob.objects.exclude(not_before=None):
        ConversionJob.objects.filter(pk=job.pk).update(not_before=job.not_before - timedelta(**time))


def run() -> None:
    call_command("run_conversions")


def photo(name: str = "bild.jpg") -> Image:
    content = io.BytesIO()
    Picture.new("RGB", (2400, 1600), "red").save(content, "JPEG")
    return Image.objects.create(title=name, file=ContentFile(content.getvalue(), name))


def film() -> Video:
    video = Video(user=get_user_model().objects.get(), title="Film", original=ContentFile(b"video", "film.mov"))
    video.save(poster=False)
    return video


def publish(block: str, value: object) -> Episode:
    episode = Episode(title="Folge", slug="folge", podcast_audio=make_audio(), body=[("overview", [(block, value)])])
    Podcast.objects.get().add_child(instance=episode)
    episode.save_revision().publish()
    return episode


def test_from_the_photo_to_its_sizes(guest, mediahelm):
    image = photo()
    episode = publish("image", image)
    page = guest.get(episode.url).text
    assert image.file.url in page  # until then visitors see the photo as it was uploaded
    assert mediahelm.requests == [] and not Rendition.objects.exists()  # the site itself neither waits nor scales

    run()
    page = guest.get(episode.url).text
    sizes = [rendition for rendition in Rendition.objects.all() if rendition.url in page]
    assert sizes and all(guest.get(size.url).status_code == 200 for size in sizes)
    assert not ConversionJob.objects.exists() and not DBTaskResult.objects.exists()
    assert mediahelm.finished >= 1 and mediahelm.jobs == {}  # nothing stays there either
    sent = len(mediahelm.requests)
    run()
    assert len(mediahelm.requests) == sent


def test_a_video(guest, mediahelm):
    video = film()
    queue_conversion(video)
    assert mediahelm.requests == []
    run()
    converted = VideoRendition.objects.get()
    assert converted.status == VideoRendition.Status.SUCCEEDED
    assert guest.get(converted.file.url).status_code == 404  # no page shows it yet
    publish("video", video)
    assert b"".join(guest.get(converted.file.url)) == FILM


@pytest.mark.parametrize("trouble", ["down", "full"])
def test_orders_wait_for_the_service(guest, mediahelm, trouble):
    setattr(mediahelm, trouble, True)
    episode = publish("image", photo())
    assert guest.get(episode.url).status_code == 200
    for _ in range(20):
        run()  # each ends by itself
        let_time_pass(minutes=2)
    assert ConversionJob.objects.filter(state="waiting").exists() and not Rendition.objects.exists()
    setattr(mediahelm, trouble, False)
    run()
    assert not ConversionJob.objects.exists() and Rendition.objects.exists()


def test_a_run_does_not_wait_until_a_computer_is_there(guest, mediahelm, monkeypatch):
    mediahelm.workers = False
    publish("image", photo())
    pauses = []
    monkeypatch.setattr(run_conversions.time, "sleep", lambda s: (pauses.append(s), let_time_pass(seconds=s + 0.01)))
    run()
    assert max(pauses) <= run_conversions.PATIENCE and sum(pauses) < 60
    [look] = DBTaskResult.objects.all()  # the next one, and none for a run that has died
    assert look.run_after > timezone.now() and ConversionJob.objects.get().state == "waiting"


def test_a_run_ends_although_there_is_more_to_do(guest, mediahelm, monkeypatch):
    publish("image", photo())
    monkeypatch.setattr(run_conversions, "RUN_SECONDS", 0)
    run()
    assert mediahelm.requests == [] and ConversionJob.objects.exists()


def test_what_a_killed_run_has_left(guest, mediahelm):
    publish("image", photo())
    DBTaskResult.objects.update(status="RUNNING")
    run()
    # Who has the order of the photo comes again after ten minutes; here the next photo takes it along.
    assert not DBTaskResult.objects.filter(status="RUNNING").exists()
    queue_conversion(film())
    let_time_pass(minutes=10)
    run()
    assert not ConversionJob.objects.exists()


def test_transcripts_and_conversions_leave_each_other_alone(guest, mediahelm):
    publish("image", photo())
    queued = DBTaskResult.objects.count()
    call_command("run_transcripts")
    assert DBTaskResult.objects.count() == queued > 0
    DBTaskResult.objects.update(backend_name="cast_transcripts")
    run()
    assert DBTaskResult.objects.count() == queued and mediahelm.requests == []


def test_without_access_the_site_scales_photos_itself(guest, settings, tmp_path):
    settings.DATA_DIR, settings.MEDIA_ROOT = tmp_path, str(tmp_path / "media")
    assert settings.CAST_RENDITION_TASK_BACKEND == "default"
    publish("image", photo())
    assert Rendition.objects.exists() and not ConversionJob.objects.exists()
    assert not queue_conversion(film())
    run()
    assert not DBTaskResult.objects.exists()


def test_after_a_restore_photos_are_ordered_again(guest, mediahelm):
    """docs/deployment.md: the orders in a copy belong to the site from before."""
    episode = publish("image", photo())
    queue_conversion(film())
    mediahelm.workers = False
    run()
    ConversionJob.objects.all().delete()
    mediahelm.workers = True
    sent = len(mediahelm.requests)
    let_time_pass(hours=1)
    run()
    assert len(mediahelm.requests) == sent and not Rendition.objects.exists()
    cache.clear()  # no copy has it
    guest.get(episode.url)  # the first visitor
    run()
    assert Rendition.objects.exists()
    # Nobody orders a video again that was waiting. Visitors get it as it was uploaded.
    assert VideoRendition.objects.get().status == VideoRendition.Status.QUEUED


def test_nobody_sees_the_access(guest, mediahelm, settings, caplog, capsys):
    settings.CAST_MEDIAHELM_API_KEY = "wrong-key"
    publish("image", photo())
    run()
    seen = caplog.text + "".join(capsys.readouterr())
    assert "unauthorized" in seen and "wrong-key" not in seen
    assert ConversionJob.objects.exists()


@pytest.mark.skipif("connection.vendor != 'sqlite'")
def test_the_question_of_the_server(guest, mediahelm):
    """docs/deployment.md has the query with which a server asks a database when a run has something to do."""
    documentation = (Path(__file__).parent.parent / "docs" / "deployment.md").read_text()
    [question] = re.findall(r"```sql\n(SELECT min.*?)\n```", documentation, re.DOTALL)

    def due() -> float | None:
        with connection.cursor() as cursor:
            return cursor.execute(question).fetchone()[0]

    assert sqlite3.sqlite_version_info >= (3, 38) and due() is None
    publish("image", photo())
    assert abs(due() - timezone.now().timestamp()) < 60
    mediahelm.workers = False
    run()
    assert due() > timezone.now().timestamp() + 1
    DBTaskResult.objects.update(backend_name="cast_transcripts")
    assert due() is None
