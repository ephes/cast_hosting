"""From the button in the CMS to the finished transcript, with a stand-in for Voxhelm."""

import re
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile

import pytest
from cast.models import Audio, Contributor, Episode, EpisodeContributor, Podcast, Transcript, TranscriptGeneration
from cast.voxhelm import VoxhelmClient, VoxhelmTranscriptService
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django_tasks_db.models import DBTaskResult
from wagtail.models import Site

from hosting.models import TranscriptJob
from hosting.package_format import one_at_a_time
from hosting.transcripts import Run

from .fake_voxhelm import KEY, FakeVoxhelm

Status = TranscriptGeneration.Status
AWAY = "Die Rechner für Transkripte sind gerade nicht erreichbar. Sobald sie wieder da sind, geht es von selbst"
LIMIT = "Das Tageslimit ist erreicht"


@pytest.fixture
def voxhelm(settings, tmp_path):
    fake = FakeVoxhelm()
    settings.CAST_VOXHELM_API_BASE = fake.url
    settings.CAST_VOXHELM_API_KEY = KEY
    settings.CAST_VOXHELM_REQUEST_TIMEOUT = 5
    settings.DATA_DIR = tmp_path
    settings.MEDIA_ROOT = tmp_path / "media"
    yield fake
    fake.close()


@pytest.fixture
def editor(voxhelm, setup_instance, client):
    setup_instance()
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    client.force_login(get_user_model().objects.get())
    return client


@pytest.fixture
def episode(editor, silence):
    return new_episode(silence, "Folge 1")


def new_episode(silence: bytes, title: str, **duration) -> Episode:
    audio = Audio(title=title, mp3=ContentFile(silence, "folge.mp3"))
    audio.save()
    Audio.objects.filter(pk=audio.pk).update(duration=timedelta(**duration or {"seconds": 1}))
    episode = Episode(title=title, slug=title.lower().replace(" ", "-"), podcast_audio=audio, live=False)
    Podcast.objects.get().add_child(instance=episode)
    episode.save_revision(clean=False)
    return episode


@pytest.fixture
def click(editor, django_capture_on_commit_callbacks):
    def click(episode: Episode):
        with django_capture_on_commit_callbacks(execute=True):
            return editor.post(f"/cms/voxhelm/episode/{episode.pk}/generate-transcript/")

    return click


def run(**options) -> None:
    call_command("run_transcripts", **options)


def state(episode: Episode) -> TranscriptGeneration:
    return TranscriptGeneration.objects.get(audio=episode.podcast_audio_id)


def edit_page(editor, episode: Episode) -> str:
    return editor.get(f"/cms/pages/{episode.pk}/edit/").text


def let_time_pass(**time) -> None:
    """Put everything that the site remembers further back."""
    past = timedelta(**time)
    for generation in TranscriptGeneration.objects.all():
        started_at = generation.started_at and generation.started_at - past
        TranscriptGeneration.objects.filter(pk=generation.pk).update(
            started_at=started_at, updated_at=generation.updated_at - past
        )
    for job in TranscriptJob.objects.all():
        TranscriptJob.objects.filter(pk=job.pk).update(started_at=job.started_at - past)


def test_from_the_click_to_the_transcript(editor, episode, click, voxhelm):
    assert "Transkript erzeugen" in edit_page(editor, episode)
    click(episode)
    assert voxhelm.requests == []  # the click does not wait for Voxhelm
    assert "Die Transkripterzeugung ist eingereiht." in edit_page(editor, episode)

    run()
    [job] = voxhelm.jobs
    sent = job["payload"]
    assert sent["model"] == "cohere" and sent["priority"] == "low" and sent["language"] == "de"
    assert sent["diarization"]["enabled"] is True and sent["input"]["kind"] == "upload"
    assert list(voxhelm.uploads.values()) == [episode.podcast_audio.mp3.size]  # the file of a draft
    run()
    assert state(episode).error_message == "Es wartet noch auf einen freien Rechner und geht dann von selbst weiter."
    job["state"] = "running"
    run()
    page = edit_page(editor, episode)
    assert "Das Transkript wird erzeugt." in page and "freien Rechner" not in page

    job["state"] = "succeeded"
    run()
    assert state(episode).status == Status.SUCCEEDED
    assert "Das Transkript wurde erzeugt." in edit_page(editor, episode)
    assert not DBTaskResult.objects.exists()
    assert len(voxhelm.jobs) == len(voxhelm.uploads) == 1


def test_named_voices_are_in_the_files_of_the_feed(editor, episode, click, voxhelm):
    click(episode)
    run()
    voxhelm.jobs[0]["state"] = "succeeded"
    run()
    eva = Contributor.objects.create(display_name="Eva Alt", slug="eva-alt")
    EpisodeContributor.objects.create(episode=episode, contributor=eva)
    episode.refresh_from_db()
    episode.save_revision(clean=False).publish()
    transcript = Transcript.objects.get()
    guest = Client(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    voice = transcript.speaker_mappings.filter(speaker_label="SPEAKER_00")
    voice.update(contributor=eva, review_state="approved", source_artifact_fingerprint=transcript.source_fingerprint)
    feed = guest.get("/show/feed/podcast/mp3/rss.xml").text
    files = re.findall(r'<podcast:transcript[^>]*url="https://podcast.example.com([^"]+)"', feed)
    assert len(files) == 2
    for file in files:
        text = guest.get(file).content.decode()
        assert "Eva Alt" in text and "Danke" in text
        assert "SPEAKER_" not in text  # the other voice has no name yet


# SOMEBODY CHANGES SOMETHING WHILE A RUN WAITS FOR VOXHELM
# ----------------------------------------------------------------------------
def replace_audio(episode, content: bytes) -> None:
    audio = Audio.objects.get(pk=episode.podcast_audio_id)
    audio.mp3 = ContentFile(content, "neuer-schnitt.mp3")
    audio.save()


@pytest.fixture
def meanwhile(monkeypatch):
    """Do something between the answer of Voxhelm and what the run makes of it."""

    def meanwhile(change, name: str = "get_job"):
        original = getattr(VoxhelmClient, name)

        def answer(*args, **kwargs):
            monkeypatch.setattr(VoxhelmClient, name, original)
            try:
                return original(*args, **kwargs)
            finally:
                change()

        monkeypatch.setattr(VoxhelmClient, name, answer)

    return meanwhile


@pytest.mark.parametrize("late", ["queued", "running", "succeeded", "failed", "away", "too slow"])
def test_a_late_answer_does_not_bring_back_what_a_new_audio_ended(
    editor, episode, click, voxhelm, silence, meanwhile, late
):
    click(episode)
    run()
    if late == "away":
        voxhelm.down = 502
    elif late == "too slow":
        let_time_pass(hours=7)
    else:
        voxhelm.jobs[0]["state"] = late
    meanwhile(lambda: replace_audio(episode, silence * 2))
    run()
    assert state(episode).status == Status.FAILED
    assert "Die Audiodatei wurde ausgetauscht" in edit_page(editor, episode)
    assert not DBTaskResult.objects.exists()
    voxhelm.down, voxhelm.jobs[0]["state"] = 0, "succeeded"
    run()
    assert state(episode).status == Status.FAILED and not Transcript.objects.exists()

    # The new file gets a job of its own.
    click(episode)
    run()
    assert len(voxhelm.jobs) == 2 and list(voxhelm.uploads.values()) == [len(silence), 2 * len(silence)]


@pytest.mark.parametrize("path", ["/v1/uploads", "/v1/jobs"])
@pytest.mark.parametrize("lost", [False, True])
def test_a_new_audio_during_the_upload(episode, click, voxhelm, silence, meanwhile, path, lost):
    click(episode)
    voxhelm.lose = path if lost else ""
    meanwhile(
        lambda: replace_audio(episode, silence * 2),
        "stage_upload" if path == "/v1/uploads" else "submit_transcription_job",
    )
    run()
    voxhelm.lose = ""
    run()
    assert state(episode).status == Status.FAILED and not DBTaskResult.objects.exists()
    assert TranscriptJob.objects.count() == 1  # whether Voxhelm has it or not


def test_a_new_audio_right_after_a_failure_of_voxhelm(episode, click, voxhelm, silence, monkeypatch):
    """django-cast has already noted the failure, which the run takes for a passing one."""
    may_try_again = Run.may_try_again

    def replaced_meanwhile(self, order):
        replace_audio(episode, silence * 2)
        return may_try_again(self, order)

    click(episode)
    voxhelm.lose = "/v1/jobs"
    monkeypatch.setattr(Run, "may_try_again", replaced_meanwhile)
    run()
    assert state(episode).status == Status.FAILED and not DBTaskResult.objects.exists()


def test_a_new_start_during_a_late_answer(episode, click, voxhelm, silence, meanwhile):
    def start_again():
        replace_audio(episode, silence * 2)
        click(episode)

    click(episode)
    run()
    meanwhile(start_again)
    run()
    assert state(episode).status == Status.QUEUED and DBTaskResult.objects.count() == 1
    run()
    assert state(episode).status == Status.RUNNING and len(voxhelm.jobs) == 2


def test_an_end_that_keeps_the_attempt(episode, click, voxhelm, meanwhile):
    """Whoever ends an order: the state alone is enough."""
    click(episode)
    run()
    meanwhile(lambda: TranscriptGeneration.objects.update(status=Status.FAILED, error_message="Ende"))
    run()
    assert (state(episode).status, state(episode).error_message) == (Status.FAILED, "Ende")
    assert not DBTaskResult.objects.exists()


# WITHOUT ACCESS
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("missing", ["CAST_VOXHELM_API_BASE", "CAST_VOXHELM_API_KEY"])
def test_without_access_there_is_no_button_and_no_error(editor, episode, click, voxhelm, settings, missing):
    setattr(settings, missing, "")
    page = edit_page(editor, episode)
    assert "Transkript-Dateien hochladen" in page or "Transkriptdateien hochladen" in page
    assert "generate-transcript" not in page and "CAST_VOXHELM" not in page
    # A page that was open before the access went.
    answer = click(episode)
    page = editor.get(answer.url).text
    assert "Transkripte lassen sich gerade nicht erzeugen." in page and "CAST_VOXHELM" not in page


def test_no_customer_sees_the_access(editor, episode, click, voxhelm, caplog, capsys):
    from cast.models import VoxhelmSettings

    site = Site.objects.get()
    stored = VoxhelmSettings.objects.create(site=site, api_token="stored", model="whisper")
    for address in (
        "/cms/settings/cast/voxhelmsettings/",
        f"/cms/settings/cast/voxhelmsettings/{stored.pk}/",
        f"/cms/settings/cast/VoxhelmSettings/{site.pk}/",
        "/admin/cast/voxhelmsettings/",
    ):
        assert editor.get(address).status_code == 404, address
        assert editor.post(address, {"model": "other"}).status_code == 404, address

    click(episode)
    voxhelm.down = 502
    run()
    voxhelm.down = 0
    run()
    assert voxhelm.jobs[0]["payload"]["model"] == "cohere"  # not what was stored in the site
    audio = episode.podcast_audio_id
    pages = [
        "/cms/",
        f"/cms/pages/{episode.pk}/edit/",
        reverse("castaudio:edit", args=[audio]),
        f"/cms/voxhelm/audio/{audio}/transcript-status/",
        reverse("cast:api:editor_episode_transcript", args=[episode.pk]),
        "/admin/django_tasks_database/dbtaskresult/",
        f"/admin/django_tasks_database/dbtaskresult/{DBTaskResult.objects.get().pk}/change/",
    ]
    for address in pages:
        answer = editor.get(address, follow=True)
        assert answer.status_code == 200, address
        assert KEY not in answer.text and voxhelm.url not in answer.text, address
    assert KEY not in caplog.text + "".join(capsys.readouterr())


# On PostgreSQL the export needs a transaction of its own.
@pytest.mark.skipif("connection.vendor != 'sqlite'")
def test_the_site_package_knows_neither_the_access_nor_the_orders(episode, click, voxhelm, tmp_path):
    click(episode)
    run()
    package = tmp_path / "site.zip"
    call_command("export_site", package)
    with ZipFile(package) as files:
        contents = b"".join(files.read(name) for name in files.namelist())
    for secret in (KEY, voxhelm.url, voxhelm.jobs[0]["id"], "dbtaskresult"):
        assert secret.encode() not in contents


# LIMITS
# ----------------------------------------------------------------------------
def test_one_job_at_a_time(editor, episode, click, voxhelm, silence):
    second = new_episode(silence, "Folge 2")
    click(episode)
    click(second)
    run()
    assert len(voxhelm.jobs) == 1
    assert "Gerade entsteht ein anderes Transkript." in edit_page(editor, second)
    voxhelm.jobs[0]["state"] = "succeeded"
    run()  # takes over the first and starts the second
    assert state(episode).status == Status.SUCCEEDED
    assert len(voxhelm.jobs) == 2 and state(second).status == Status.RUNNING
    assert state(second).error_message == ""


def test_a_run_hands_over_one_job(episode, click, voxhelm, silence, monkeypatch):
    """The server counts one for each run, also when Voxhelm is done with it at once."""
    second = new_episode(silence, "Folge 2")
    click(episode)
    click(second)
    submit = voxhelm.submit

    def done_at_once(payload):
        answer = submit(payload)
        voxhelm.jobs[-1]["state"] = "succeeded"
        return answer

    monkeypatch.setattr(voxhelm, "submit", done_at_once)
    run()
    assert (len(voxhelm.jobs), TranscriptJob.objects.count()) == (1, 1)
    assert state(episode).status == Status.SUCCEEDED and state(second).status == Status.QUEUED
    run()
    assert (len(voxhelm.jobs), TranscriptJob.objects.count()) == (2, 2)
    assert state(second).status == Status.SUCCEEDED


def test_a_job_whose_answer_got_lost_keeps_its_place(editor, episode, click, voxhelm, silence, settings):
    """With the last free place of the day, of the site and of the server."""
    settings.TRANSCRIPTS_PER_DAY = 1
    second = new_episode(silence, "Folge 2")
    click(episode)
    click(second)
    voxhelm.lose = "/v1/jobs"
    run()
    # Voxhelm has a job that the site does not know, and it counts.
    assert (len(voxhelm.jobs), TranscriptJob.objects.count()) == (1, 1)
    assert state(episode).voxhelm_job_id == ""
    assert "Gerade entsteht ein anderes Transkript." in edit_page(editor, second)
    first_row, second_row = DBTaskResult.objects.order_by("enqueued_at")
    assert second_row.run_after == first_row.run_after  # or the first would use up its attempts in no time
    voxhelm.lose = ""
    run(no_new=True)  # the server has no place left, but this one is taken already
    assert state(episode).status == Status.RUNNING
    assert [job.job_id for job in TranscriptJob.objects.all()] == [voxhelm.jobs[0]["id"]]
    voxhelm.jobs[0]["state"] = "succeeded"
    run(no_new=True)
    assert state(episode).status == Status.SUCCEEDED
    run()
    assert len(voxhelm.jobs) == 1 and LIMIT in edit_page(editor, second)


def test_the_one_with_a_lost_answer_goes_first(episode, click, voxhelm, silence):
    second = new_episode(silence, "Folge 2")
    click(second)
    voxhelm.lose = "/v1/jobs"
    run()
    click(episode)
    enqueued = DBTaskResult.objects.order_by("enqueued_at").first().enqueued_at
    DBTaskResult.objects.filter(worker_ids=[]).update(enqueued_at=enqueued - timedelta(hours=1))
    voxhelm.lose = ""
    run()
    assert state(second).status == Status.RUNNING and state(episode).status == Status.QUEUED
    assert len(voxhelm.jobs) == 1


def test_a_place_of_yesterday_counts_again(episode, click, voxhelm, settings):
    settings.TRANSCRIPTS_PER_DAY = 1
    click(episode)
    voxhelm.lose = "/v1/jobs"
    run()
    TranscriptJob.objects.update(started_at=timezone.now() - timedelta(days=1))
    run(no_new=True)
    assert state(episode).status == Status.QUEUED and state(episode).voxhelm_job_id == ""
    voxhelm.lose = ""
    run()
    assert TranscriptJob.objects.get().started_at > timezone.now() - timedelta(minutes=1)


@pytest.mark.parametrize(("name", "value"), [("TRANSCRIPTS_PER_DAY", 1), ("TRANSCRIPT_HOURS_PER_DAY", 1.5)])
def test_the_limit_of_a_day(editor, click, voxhelm, silence, settings, name, value):
    first, second = (new_episode(silence, title, hours=1) for title in ("Folge 1", "Folge 2"))
    setattr(settings, name, value)
    click(first)
    run()
    voxhelm.jobs[0]["state"] = "succeeded"
    first.podcast_audio.delete()  # does not give the limit back
    click(second)
    run()
    assert len(voxhelm.jobs) == 1
    text = f"{LIMIT}: höchstens {settings.TRANSCRIPTS_PER_DAY} Transkripte und "
    text += f"{str(settings.TRANSCRIPT_HOURS_PER_DAY).replace('.', ',')} Stunden Audio am Tag. Ab morgen geht es"
    assert text in edit_page(editor, second)
    # The server need not call every minute until then, and the order does not go stale meanwhile.
    [row] = DBTaskResult.objects.all()
    assert timedelta(0) < row.run_after - timezone.now() <= timedelta(hours=1)
    let_time_pass(hours=5)
    run()
    let_time_pass(hours=5)
    assert state(second).is_active
    let_time_pass(hours=24)
    TranscriptGeneration.objects.update(updated_at=timezone.now())
    run()
    assert len(voxhelm.jobs) == 2


def test_the_limit_of_the_server(editor, episode, click, voxhelm):
    click(episode)
    run(no_new=True)
    assert voxhelm.requests == []
    assert "Spätestens morgen geht es von selbst weiter." in edit_page(editor, episode)
    run()
    voxhelm.jobs[0]["state"] = "succeeded"
    run(no_new=True)  # what has begun may end
    assert state(episode).status == Status.SUCCEEDED


@pytest.mark.parametrize("duration", [{"hours": 4, "seconds": 1}, None])
def test_a_recording_that_is_too_long(editor, click, voxhelm, silence, settings, duration):
    episode = new_episode(silence, "Folge 1", **duration or {})
    if duration is None:
        settings.TRANSCRIPT_MAX_HOURS = 0.0001
    click(episode)
    run()
    assert "Diese Aufnahme ist länger als" in edit_page(editor, episode)
    assert state(episode).status == Status.FAILED and voxhelm.requests == []


def test_a_file_that_is_too_large(editor, episode, click, voxhelm, settings):
    settings.CAST_VOXHELM_UPLOAD_MAX_BYTES = 1000
    click(episode)
    run()
    assert "Die Audiodatei ist zu groß für ein Transkript" in edit_page(editor, episode)
    assert not voxhelm.uploads


# VOXHELM IS NOT THERE
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["off", "proxy"])
def test_an_order_waits_for_voxhelm(editor, episode, click, voxhelm, settings, how):
    if how == "off":
        settings.CAST_VOXHELM_API_BASE = "http://127.0.0.1:9"
    else:
        voxhelm.down = 502
    click(episode)
    run()
    page = edit_page(editor, episode)
    assert AWAY in page and "Die Transkripterzeugung ist eingereiht." in page and "Bad Gateway" not in page
    settings.CAST_VOXHELM_API_BASE, voxhelm.down = voxhelm.url, 0
    run()
    assert len(voxhelm.jobs) == 1 and state(episode).error_message == ""


def test_an_order_does_not_wait_for_ever(editor, episode, click, voxhelm, caplog):
    voxhelm.down = 502
    click(episode)
    run()
    let_time_pass(hours=7)
    run()
    page = edit_page(editor, episode)
    assert "Die Rechner für Transkripte waren nicht erreichbar." in page and "Erneut versuchen" in page
    assert "Voxhelm cannot be reached: " in caplog.text and "waited too long" in caplog.text
    voxhelm.down = 0
    click(episode)
    run()
    assert len(voxhelm.jobs) == 1


def test_voxhelm_goes_away_during_the_job(editor, episode, click, voxhelm, caplog):
    click(episode)
    run()
    voxhelm.down = 503
    run()
    assert state(episode).status == Status.RUNNING and state(episode).error_message.startswith(AWAY)
    voxhelm.down, voxhelm.jobs[0]["state"] = 0, "running"
    run()
    assert state(episode).error_message == ""
    voxhelm.down = 503
    let_time_pass(hours=6)
    run()
    assert "Das Transkript war nach 6 Stunden noch nicht fertig." in edit_page(editor, episode)
    assert "still away after 21600 seconds" in caplog.text
    # Started again, it finds the job that is there.
    voxhelm.down, voxhelm.jobs[0]["state"] = 0, "succeeded"
    click(episode)
    run()
    assert state(episode).status == Status.SUCCEEDED
    assert len(voxhelm.jobs) == len(voxhelm.uploads) == 1
    assert TranscriptJob.objects.count() == 1


@pytest.mark.parametrize("path", ["/v1/uploads", "/v1/jobs"])
def test_a_connection_that_breaks_during_the_upload(editor, episode, click, voxhelm, path):
    voxhelm.lose = path
    click(episode)
    run()
    assert state(episode).status == Status.QUEUED and state(episode).error_message.startswith(AWAY)
    voxhelm.lose = ""
    run()
    assert state(episode).status == Status.RUNNING and len(voxhelm.jobs) == 1
    assert len(voxhelm.uploads) == (2 if path == "/v1/uploads" else 1)


def test_a_connection_that_always_breaks_during_the_upload(editor, episode, click, voxhelm):
    voxhelm.lose = "/v1/uploads"
    click(episode)
    for _ in range(4):
        run()
    assert len(voxhelm.uploads) == 3
    assert not TranscriptJob.objects.exists()  # without a complete upload there is no job
    assert "Die Rechner für Transkripte waren nicht erreichbar." in edit_page(editor, episode)


def test_a_result_that_cannot_be_loaded_is_tried_again(editor, episode, click, voxhelm):
    click(episode)
    run()
    voxhelm.jobs[0]["state"] = "succeeded"
    voxhelm.lose = "/v1/artifacts/vtt"
    run()
    assert state(episode).status == Status.RUNNING and state(episode).error_message.startswith(AWAY)
    voxhelm.lose = ""
    run()
    assert state(episode).status == Status.SUCCEEDED


@pytest.mark.parametrize("problem", ["job failed", "wrong key", "job is gone", "error of our own"])
def test_technical_messages_are_only_in_the_log(
    editor, episode, click, voxhelm, settings, monkeypatch, caplog, problem
):
    def broken(*args, **kwargs):
        raise RuntimeError("no such table")

    click(episode)
    if problem == "wrong key":
        settings.CAST_VOXHELM_API_KEY = "old-key"
    elif problem == "error of our own":
        monkeypatch.setattr(VoxhelmTranscriptService, "submit_for_audio", broken)
    run()
    if problem == "job failed":
        voxhelm.jobs[0]["state"] = "failed"
    elif problem == "job is gone":
        voxhelm.jobs.clear()
    run()
    page = edit_page(editor, episode)
    assert "Das Transkript konnte nicht erzeugt werden. Bitte versuche es noch einmal" in page
    details = {
        "job failed": "Remote worker reported a terminal failure.",
        "wrong key": "Invalid bearer token.",
        "job is gone": "Job not found.",
        "error of our own": "no such table",
    }[problem]
    assert details in caplog.text and details not in page
    # What Voxhelm refused is no job, and a place is for a job.
    assert TranscriptJob.objects.count() == (problem in {"job failed", "job is gone"})
    assert "old-key" not in caplog.text
    assert not DBTaskResult.objects.exists()

    settings.CAST_VOXHELM_API_KEY = KEY
    monkeypatch.undo()
    click(episode)
    run()
    assert state(episode).status == Status.RUNNING and voxhelm.jobs[-1]["state"] == "queued"


def test_publishing_does_not_depend_on_it(editor, episode, click, voxhelm):
    voxhelm.down = 502
    click(episode)
    run()
    voxhelm.requests.clear()
    episode.get_latest_revision().publish()
    assert Episode.objects.get(pk=episode.pk).live
    assert edit_page(editor, episode) and voxhelm.requests == []
    assert editor.get("/show/feed/podcast/mp3/rss.xml").status_code == 200


# RUNS
# ----------------------------------------------------------------------------
class Killed(BaseException):
    pass


def test_a_run_that_is_killed_loses_nothing(editor, episode, click, voxhelm, monkeypatch):
    def killed(*args, **kwargs):
        raise Killed

    click(episode)
    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr("cast.voxhelm.uploads.AudioUpload.stage", killed)
        run()
    assert state(episode).status == Status.RUNNING and not voxhelm.jobs
    run()  # not only when the order counts as interrupted, after hours
    assert len(voxhelm.jobs) == 1
    voxhelm.jobs[0]["state"] = "succeeded"
    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(VoxhelmTranscriptService, "_save_artifacts", killed)
        run()
    run()
    assert state(episode).status == Status.SUCCEEDED and not DBTaskResult.objects.exists()


def test_a_job_counts_once_after_a_kill(episode, click, voxhelm, monkeypatch):
    def killed(*args, **kwargs):
        raise Killed

    click(episode)
    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(VoxhelmClient, "look_at_job", killed)  # django-cast has just noted the job
        run()
    assert state(episode).voxhelm_job_id
    run()
    assert [job.job_id for job in TranscriptJob.objects.all()] == [voxhelm.jobs[0]["id"]]


def test_a_refusal_after_a_lost_answer_keeps_the_place(episode, click, voxhelm, settings):
    click(episode)
    voxhelm.lose = "/v1/jobs"
    run()
    voxhelm.lose = ""
    settings.CAST_VOXHELM_API_KEY = "old-key"
    run()
    assert state(episode).status == Status.FAILED
    assert len(voxhelm.jobs) == TranscriptJob.objects.count() == 1


def test_an_audio_that_kills_every_run_is_given_up(editor, episode, click, voxhelm, monkeypatch):
    def killed(*args, **kwargs):
        raise Killed

    click(episode)
    with monkeypatch.context() as patch:
        patch.setattr("cast.voxhelm.uploads.AudioUpload.stage", killed)
        for _ in range(3):
            with pytest.raises(Killed):
                run()
        run()
    assert state(episode).status == Status.FAILED


def test_a_result_that_kills_every_run_is_given_up(episode, click, voxhelm, monkeypatch):
    def killed(*args, **kwargs):
        raise Killed

    click(episode)
    run()
    voxhelm.jobs[0]["state"] = "succeeded"
    monkeypatch.setattr(VoxhelmTranscriptService, "_save_artifacts", killed)
    for _ in range(3):
        with pytest.raises(Killed):
            run()
    let_time_pass(hours=6)
    run()
    assert state(episode).status == Status.FAILED and not DBTaskResult.objects.exists()


def test_runs_do_not_overlap(episode, click, voxhelm, capsys):
    click(episode)
    with one_at_a_time("transcripts.lock"):
        run()
    assert "still at work" in capsys.readouterr().out and not voxhelm.requests


def test_a_deleted_audio_takes_its_order_along(episode, click, voxhelm):
    click(episode)
    run()
    episode.podcast_audio.delete()
    run()
    assert not DBTaskResult.objects.exists()


@pytest.mark.skipif("connection.vendor != 'sqlite'")
def test_the_question_of_the_server(episode, click, voxhelm):
    """docs/deployment.md has the query with which a server asks a database whether a run has something to do."""
    documentation = (Path(__file__).parent.parent / "docs" / "deployment.md").read_text()
    [question] = re.findall(r"```sql\n(SELECT EXISTS.*?)\n```", documentation, re.DOTALL)

    def due() -> bool:
        with connection.cursor() as cursor:
            return bool(cursor.execute(question).fetchone()[0])

    assert not due()
    click(episode)
    assert due()
    run()
    assert not due()  # it has just looked
    DBTaskResult.objects.update(run_after=timezone.now() - timedelta(seconds=1))
    assert due()
    DBTaskResult.objects.update(run_after=timezone.now() + timedelta(hours=1), status="RUNNING")
    assert due()  # a run was killed
