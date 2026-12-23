"""Take over a podcast from the feed of its old host.

Every episode is stored completely or not at all, and one that is already there
is left alone. So an import that stopped goes on when it is started again.
"""

import fcntl
import io
import json
import logging
import os
import shutil
import signal
import subprocess
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from cast import appsettings
from cast.feeds import rotate_feed_cache_generation
from cast.models import Audio, Episode, ItunesArtWork, Podcast, Season
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.images import ImageFile
from django.core.validators import validate_email
from django.db import transaction
from django.utils.text import slugify
from PIL import Image as PillowImage
from podcast_feed_reader import Episode as FeedEpisode
from podcast_feed_reader import Feed, FeedError, download, read_feed
from wagtail.images import get_image_model

from .episodes import PLAYER_ID
from .show_notes import clean_html, split_notes

logger = logging.getLogger(__name__)

# An order of the hosting ends after 15 minutes without a sign of life.
AUDIO_SECONDS = 10 * 60
COVER_MAX_BYTES = 20 * 1024**2
COVER_MAX_PIXELS = 6000 * 6000
COVER_SECONDS = 60
MIN_FREE_BYTES = 5 * 1024**3  # the disk belongs to all instances of the host
MAX_FAILURES_IN_A_ROW = 5
# Written at full speed, a long podcast fills the cache of the disk, and every site of the host waits for it.
WRITE_BYTES_PER_SECOND = 10 * 1024**2
WRITE_BLOCK = 4 * 1024**2
MESSAGE_LENGTH = 900

EXPLICIT = {"yes": 1, "no": 2, "clean": 3}  # the choices of django-cast
COVER_SUFFIXES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}

# Report a step: name, state (running, ok or failed), message, current, total
Report = Callable[[str, str, str, int | None, int | None], None]


class ImportFailed(Exception):
    """The import stopped or something is missing. The text is one sentence for the customer."""


@contextmanager
def only_one_import() -> Iterator[None]:
    with Path(settings.DATA_DIR, "import.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ImportFailed("Another import is still running.") from None
        yield


@contextmanager
def _stop_waits() -> Iterator[None]:
    """Let a stop from outside (SIGTERM) take effect only after this block."""
    stops: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, _frame: stops.append(number))
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)
        if stops:
            signal.raise_signal(signal.SIGTERM)


def import_feed(url: str, report: Report, *, limit: int | None = None, dry_run: bool = False) -> None:
    """Take over the ``limit`` newest episodes, or all, and the data of the podcast."""
    report("feed", "running", "", None, None)
    try:
        feed = read_feed(url)
    except FeedError as error:
        report("feed", "failed", str(error), None, None)
        raise ImportFailed(str(error)) from error
    report("feed", "ok", f"{feed.title}: {_count(len(feed.episodes))}", None, None)

    podcast = Podcast.objects.first()
    known = _known_guids(podcast) if podcast else set()
    wanted, left_out, there = _choose(feed.episodes[:limit], known)
    if dry_run:
        report("episodes", "ok", _summary(len(wanted), there, left_out, "would be imported"), None, None)
        return
    if podcast is None:
        raise ImportFailed("There is no podcast on this site yet; run setup_instance first.")

    editor = get_user_model().objects.filter(is_superuser=True).order_by("pk").first()
    cover_problem = _take_over_podcast(feed, podcast.pk, editor, report)
    imported, problems = _take_over_episodes(wanted, there, podcast.pk, editor, report)
    rotate_feed_cache_generation()  # show the episodes in the feed at once
    summary = _summary(imported, there, left_out, "imported")
    total = there + len(wanted)
    if missing := len(wanted) - imported:
        again = f"{missing} of {total} episodes are missing, start the import again to fetch them. "
        summary = (again + " ".join(problems[:5]))[:MESSAGE_LENGTH]
    report("episodes", "failed" if missing else "ok", summary, there + imported, total)
    if missing or cover_problem:
        raise ImportFailed(summary if missing else cover_problem)


def _known_guids(podcast: Podcast) -> set[str]:
    guids: set[str] = set()
    for external_guid, uuid in Episode.objects.child_of(podcast).values_list("external_guid", "uuid"):
        guids.update((external_guid, str(uuid)))
    return guids


def _choose(episodes: tuple[FeedEpisode, ...], known: set[str]) -> tuple[list[FeedEpisode], list[str], int]:
    """The episodes to import, why others cannot be, and how many are already there."""
    wanted: list[FeedEpisode] = []
    left_out: list[str] = []
    there = 0
    chosen: set[str] = set()
    for episode in episodes:
        if not episode.audio_url:
            left_out.append(f"{_name(episode)} has no audio.")
        elif episode.published_at is None:
            left_out.append(f"{_name(episode)} has no valid date.")
        elif episode.guid in chosen:
            left_out.append(f"{_name(episode)} has the same GUID as another episode.")
        else:
            chosen.add(episode.guid)
            if episode.guid in known:
                there += 1
            else:
                wanted.append(episode)
    return wanted, left_out, there


def _name(episode: FeedEpisode) -> str:
    return f"“{(episode.title or episode.guid)[:80]}”"


def _count(number: int) -> str:
    return f"{number} episode{'' if number == 1 else 's'}"


def _summary(imported: int, there: int, left_out: list[str], done: str) -> str:
    parts = [f"{_count(imported)} {done}"]
    if there:
        parts.append(f"{there} already there")
    if left_out:
        parts.append(f"{len(left_out)} left out")
    return " ".join([", ".join(parts) + ".", *left_out[:5]])[:MESSAGE_LENGTH]


# THE PODCAST
# ----------------------------------------------------------------------------
def _take_over_podcast(feed: Feed, pk: int, editor: AbstractUser | None, report: Report) -> str:
    """Fill the podcast page as long as nobody has edited it, and return what is wrong with the cover."""
    report("podcast", "running", "", None, None)
    cover, problem = None, ""
    podcast = Podcast.objects.get(pk=pk)
    if feed.image_url and podcast.itunes_artwork_id is None and not _is_edited(podcast):
        try:
            cover = _load_cover(feed.image_url)
        except (FeedError, ValueError) as error:
            problem = f"The cover is missing: {error}"

    with _stop_waits(), transaction.atomic():
        podcast = Podcast.objects.select_for_update().get(pk=pk)  # it may have changed during the download
        if not _is_edited(podcast):
            is_new = podcast.revisions.count() <= 1
            if is_new:
                _fill_texts(podcast, feed)
            if cover is not None:
                _add_cover(podcast, cover, editor)
            if is_new or cover is not None:
                podcast.save_revision().publish()  # without a user, see _is_edited
    report("podcast", "failed" if problem else "ok", problem, None, None)
    return problem


def _is_edited(podcast: Podcast) -> bool:
    """Whether a person changed the page: only the first revision, from setup_instance, and theirs have a user."""
    users = podcast.revisions.order_by("pk").values_list("user", flat=True)
    return not podcast.live or any(users[1:])


def _fill_texts(podcast: Podcast, feed: Feed) -> None:
    categories = json.dumps(feed.categories, ensure_ascii=False) if feed.categories else ""
    values = {
        "subtitle": feed.subtitle[:255],
        "description": clean_html(feed.description),
        "email": _valid_email(feed.email),
        "itunes_categories": categories if len(categories) <= 512 else "",
        "itunes_type": feed.type,
    }
    for name, value in values.items():
        if value and not getattr(podcast, name):
            setattr(podcast, name, value)
    podcast.author = feed.author[:255] or podcast.author  # setup_instance put the title there
    podcast.explicit = EXPLICIT.get(feed.explicit, EXPLICIT["no"])


def _valid_email(text: str) -> str:
    try:
        validate_email(text)
    except ValidationError:
        return ""
    return text


def _load_cover(url: str) -> ContentFile:
    content = io.BytesIO()
    download(url, content, max_bytes=COVER_MAX_BYTES, seconds=COVER_SECONDS)
    content.seek(0)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", PillowImage.DecompressionBombWarning)  # the limit below is lower
            with PillowImage.open(content, formats=list(COVER_SUFFIXES)) as image:
                if image.width * image.height > COVER_MAX_PIXELS:
                    raise ValueError("it has too many pixels.")
                suffix = COVER_SUFFIXES[image.format]
                image.load()
    except (OSError, SyntaxError, PillowImage.DecompressionBombError) as error:
        raise ValueError("it is not a JPEG, PNG, WebP or GIF image.") from error
    return ContentFile(content.getvalue(), name=f"cover{suffix}")


def _add_cover(podcast: Podcast, cover: ContentFile, editor: AbstractUser | None) -> None:
    """The feed and the pages have a field of their own for it."""
    podcast.itunes_artwork = ItunesArtWork.objects.create(original=ImageFile(io.BytesIO(cover.read()), cover.name))
    if podcast.cover_image is None:
        image = get_image_model()(title=podcast.title, uploaded_by_user=editor)
        cover.seek(0)
        image.file = ImageFile(io.BytesIO(cover.read()), cover.name)
        image.save()
        podcast.cover_image = image


# THE EPISODES
# ----------------------------------------------------------------------------
def _take_over_episodes(
    episodes: list[FeedEpisode], there: int, podcast_pk: int, editor: AbstractUser | None, report: Report
) -> tuple[int, list[str]]:
    """Import the episodes and return how many are new and what went wrong.

    ``there`` episodes came with an earlier run; the progress counts them, so that it goes on where that one stopped.
    """
    imported = in_a_row = 0
    problems: list[str] = []
    total = there + len(episodes)
    for number, episode in enumerate(episodes, start=there):
        report("episodes", "running", episode.title[:200], number, total)
        if shutil.disk_usage(settings.DATA_DIR).free < MIN_FREE_BYTES:
            problems.append("The server has not enough free space.")
            break
        try:
            with _downloaded_audio(episode.audio_url) as path:
                # Another sign of life, because storing a large file can take minutes as well.
                report("episodes", "running", episode.title[:200], number, total)
                with _stop_waits():
                    _store_episode(episode, path, podcast_pk, editor)
            imported += 1
            in_a_row = 0
        except (FeedError, ValidationError, ValueError, RecursionError, subprocess.SubprocessError) as error:
            logger.warning("Episode not imported", exc_info=True)
            reason = str(error) if isinstance(error, FeedError) else "Its data or its audio file is not valid."
            problems.append(f"{_name(episode)}: {reason}")
            in_a_row += 1
            if in_a_row == MAX_FAILURES_IN_A_ROW:
                break
    return imported, problems


@contextmanager
def _downloaded_audio(url: str) -> Iterator[Path]:
    path = Path(settings.DATA_DIR, "import.tmp")
    try:
        with path.open("wb") as output:
            max_bytes = int(appsettings.CAST_AUDIO_UPLOAD_MAX_BYTES)
            writer = SteadyWriter(output)
            download(url, writer, max_bytes=max_bytes, seconds=AUDIO_SECONDS)
            writer.settle()
        yield path
    finally:
        path.unlink(missing_ok=True)


class SteadyWriter:
    """Writes in small blocks that are on the disk before the next one, and no faster than others can bear."""

    def __init__(self, file: BinaryIO) -> None:
        self.file = file
        self.waiting = 0  # bytes that may not be on the disk yet
        self.since = time.monotonic()

    def write(self, data: bytes) -> int:
        self.waiting += len(data)
        written = self.file.write(data)
        if self.waiting >= WRITE_BLOCK:
            self.settle()
        return written

    def settle(self) -> None:
        self.file.flush()
        os.fsync(self.file.fileno())
        time.sleep(max(0.0, self.since + self.waiting / WRITE_BYTES_PER_SECOND - time.monotonic()))
        self.waiting, self.since = 0, time.monotonic()


class DownloadedFile(File):
    """The storage on the local disk moves it instead of writing the whole audio a second time."""

    def temporary_file_path(self) -> str:
        return str(self.file.name)


def _store_episode(source: FeedEpisode, path: Path, podcast_pk: int, editor: AbstractUser | None) -> None:
    title = (source.title or source.guid)[:255]
    slug = slugify(title) or f"episode-{uuid4().hex[:8]}"
    audio_format = _audio_format(path)
    measured = Audio._get_audio_duration(path)  # fails if there is no audio in the file
    audio = Audio(
        user=editor, title=title, duration=timedelta(seconds=source.duration) if source.duration else measured
    )
    file = getattr(audio, audio_format)
    # Stored before the transaction: a slow storage must not hold the only write lock of SQLite.
    with path.open("rb") as content:
        file.save(f"{slug[:60]}.{audio_format}", DownloadedFile(content), save=False)
    try:
        audio.size_to_metadata()
        with transaction.atomic():
            audio.save(duration=False, cache_file_sizes=False)
            # Read again for each episode, because the customer may already add pages.
            podcast = Podcast.objects.get(pk=podcast_pk)
            episode = Episode(
                title=title,
                # Wagtail makes a free slug from the title if there is one.
                slug="" if slugify(title) else slug,
                owner=editor,
                live=False,
                visible_date=source.published_at,
                body=json.dumps(_body(source.notes, audio)),
                podcast_audio=audio,
                external_guid=source.guid,
                episode_number=source.number,
                episode_type=source.type,
                season=_season(podcast, source.season),
                explicit=EXPLICIT.get(source.explicit, podcast.explicit),
            )
            podcast.add_child(instance=episode)
            episode.full_clean()
            episode.save_revision(user=editor).publish(user=editor)
    except BaseException:
        # An error can also come from a hook that runs after the commit.
        if audio.pk is None or not Audio.objects.filter(pk=audio.pk).exists():
            file.storage.delete(file.name)
        raise


def _audio_format(path: Path) -> str:
    """The format after the content, because feeds and servers often name another one."""
    with path.open("rb") as file:
        start = file.read(64)
    if start.startswith(b"ID3") or (start[:1] == b"\xff" and start[1:2] >= b"\xe0"):
        return "mp3"
    if start[4:8] == b"ftyp":
        return "m4a"
    if start.startswith(b"OggS"):
        return "opus" if b"OpusHead" in start else "oga"
    raise ValueError("not an audio file")


def _season(podcast: Podcast, number: int | None) -> Season | None:
    return Season.objects.get_or_create(podcast=podcast, number=number)[0] if number else None


def _body(notes: str, audio: Audio) -> list[dict]:
    """The notes and the audio: without a block in the text the page has no player."""
    overview, detail = split_notes(notes)
    blocks = [_block("paragraph", overview)] if overview else []
    body = [_block("overview", [*blocks, {"type": "audio", "value": audio.pk, "id": PLAYER_ID}])]
    if detail:
        body.append(_block("detail", [_block("paragraph", detail)]))
    return body


def _block(kind: str, value: object) -> dict:
    return {"type": kind, "value": value, "id": str(uuid4())}
