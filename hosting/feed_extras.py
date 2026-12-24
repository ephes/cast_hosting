"""Chapters, transcripts and people of a feed, for the episodes that are already here.

An episode only gets a kind that it has nothing of. So what the customer made of it stays, and the next run
fetches what was missing. Nothing here stops a move: what fails is counted and named.
"""

import io
import logging
import signal
import warnings
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from cast.models import Audio, ChapterMark, Contributor, ContributorLink, Episode, EpisodeContributor, Transcript
from cast.transcripts.interchange import read_transcript, write_artifacts
from cast.transcripts.parsing import MAX_STORED_TRANSCRIPT_JSON_BYTES, TranscriptArtifactError
from cast.transcripts.services import SpeakerMappingDecision, record_speaker_mapping_decisions
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.images import ImageFile
from django.core.validators import URLValidator
from django.db import transaction
from django.utils.text import slugify
from PIL import Image as PillowImage
from podcast_feed_reader import Chapter, FeedError, Person, download, read_chapters
from podcast_feed_reader import Episode as FeedEpisode
from wagtail.images import get_image_model

logger = logging.getLogger(__name__)

IMAGE_MAX_BYTES = 20 * 1024**2
IMAGE_MAX_PIXELS = 6000 * 6000
IMAGE_SECONDS = 60
IMAGE_SUFFIXES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
TRANSCRIPT_SECONDS = 60
MAX_TIMEOUTS_IN_A_ROW = 5
MESSAGE_LENGTH = 900

ROLES = {EpisodeContributor.ROLE_HOST, EpisodeContributor.ROLE_GUEST}
# WebVTT has sentences and speakers, JSON often only words, and SRT, which has several names, no speakers.
TRANSCRIPT_TYPES = ["text/vtt", "application/json"]
SERVICES = {
    "github.com": ContributorLink.SERVICE_GITHUB,
    "twitter.com": ContributorLink.SERVICE_TWITTER,
    "x.com": ContributorLink.SERVICE_TWITTER,
    "linkedin.com": ContributorLink.SERVICE_LINKEDIN,
    "youtube.com": ContributorLink.SERVICE_YOUTUBE,
}

# Report a step: name, state (running, ok or failed), message, current, total
Report = Callable[[str, str, str, int | None, int | None], None]


class NotTaken(Exception):
    """Something of an episode did not come along. The text is one sentence for the customer."""


@contextmanager
def stop_waits() -> Iterator[None]:
    """Let a stop from outside (SIGTERM) take effect only after this block."""
    stops: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, _frame: stops.append(number))
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)
        if stops:
            signal.raise_signal(signal.SIGTERM)


def quoted(name: str) -> str:
    return f"“{name[:80]}”"


def load_image(url: str, name: str) -> ContentFile:
    """The picture at this address, or a FeedError or ValueError that says what is wrong with it."""
    content = io.BytesIO()
    download(url, content, max_bytes=IMAGE_MAX_BYTES, seconds=IMAGE_SECONDS)
    content.seek(0)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", PillowImage.DecompressionBombWarning)  # the limit below is lower
            with PillowImage.open(content, formats=list(IMAGE_SUFFIXES)) as image:
                if image.width * image.height > IMAGE_MAX_PIXELS:
                    raise ValueError("it has too many pixels.")
                suffix = IMAGE_SUFFIXES[image.format]
                image.load()
    except (OSError, SyntaxError, PillowImage.DecompressionBombError) as error:
        raise ValueError("it is not a JPEG, PNG, WebP or GIF image.") from error
    return ContentFile(content.getvalue(), name=f"{name}{suffix}")


class OldHost:
    """Gets no more questions of a kind after several timeouts in a row, which would take hours."""

    def __init__(self) -> None:
        self.timeouts: dict[str, list[str]] = {}

    def ask(self, kind: str, load: Callable[..., Any], *args: object) -> Any:
        before = self.timeouts.pop(kind, [])
        if len(before) < MAX_TIMEOUTS_IN_A_ROW:
            try:
                return load(*args)
            except FeedError as error:
                if error.code == "timeout":
                    self.timeouts[kind] = [*before, str(error)]
                raise
        self.timeouts[kind] = before
        raise FeedError("timeout", before[-1])


def take_over_extras(sources: Iterable[FeedEpisode], editor: AbstractUser | None, report: Report) -> None:
    """Add what the episodes on this site do not have yet, and report what could not be added."""
    pages: dict[str, int] = {}
    for pk, uuid, external_guid in Episode.objects.values_list("pk", "uuid", "external_guid"):
        pages |= {str(uuid): pk, external_guid: pk}
    work = [(source, pages[source.guid]) for source in sources if source.extras and source.guid in pages]
    if not work:
        return
    old_host = OldHost()
    missing: Counter[str] = Counter()
    problems: list[str] = []

    def attempt(kind: str, name: str, action: Callable[..., None], *args: object) -> None:
        try:
            action(*args)
            return
        except (FeedError, NotTaken) as error:
            problem = str(error)
        except Exception:
            logger.warning("Not taken over: %s", kind, exc_info=True)
            problem = "Its data is not valid."
        missing[kind] += 1
        problems.append(f"{quoted(name)}: {INTRODUCTIONS[kind]} {problem}")

    for number, (source, pk) in enumerate(work):
        name = source.title or source.guid
        report("extras", "running", name[:200], number, len(work))
        # The people come first: a transcript only shows the names of those who belong to the episode.
        attempt("people", name, _add_people, source, pk, editor)
        audio = Audio.objects.filter(episodes=pk).first()
        if audio is not None:
            attempt("chapters", name, _add_chapters, old_host, source, audio)
            attempt("transcripts", name, _add_transcript, old_host, source, audio, pk)
    for person in _without_picture(source for source, _ in work):
        report("extras", "running", person.name[:200], len(work), len(work))
        attempt("pictures", person.name, _add_picture, old_host, person, editor)

    message = " ".join([COUNTS[kind] % missing[kind] for kind in COUNTS if missing[kind]] + problems[:5])
    report("extras", "failed" if missing else "ok", message[:MESSAGE_LENGTH], len(work), len(work))


# How often something is missing, then for each case what it is. The hosting translates these sentences.
COUNTS = {
    "people": "Episodes without their people: %s.",
    "chapters": "Episodes without their chapters: %s.",
    "transcripts": "Episodes without their transcript: %s.",
    "pictures": "People without their picture: %s.",
}
INTRODUCTIONS = {
    "people": "The people are missing:",
    "chapters": "The chapters are missing:",
    "transcripts": "The transcript is missing:",
    "pictures": "The picture is missing:",
}


# PEOPLE
# ----------------------------------------------------------------------------
def _known_people() -> dict[str, Contributor]:
    """The same name is the same person: feeds have no better mark, and links and pictures change."""
    known: dict[str, Contributor] = {}
    for contributor in Contributor.objects.order_by("pk"):
        known.setdefault(_key(contributor.display_name), contributor)
    return known


def _key(name: str) -> str:
    return " ".join(name[:128].split()).casefold()


def _add_people(source: FeedEpisode, pk: int, editor: AbstractUser | None) -> None:
    people: dict[tuple[str, str], Person] = {}
    for person in source.people:
        if person.role in ROLES:
            people.setdefault((_key(person.name), person.role), person)
    if not people or EpisodeContributor.objects.filter(episode=pk).exists():
        return
    with stop_waits(), transaction.atomic():
        episode = Episode.objects.select_for_update().get(pk=pk)
        if not episode.live or episode.contributor_assignments.exists():
            return  # the customer took it offline or was faster
        if episode.has_unpublished_changes:
            raise NotTaken("The episode has changes that are not published.")
        known = _known_people()
        assignments = []
        for (key, role), person in people.items():
            contributor = known.get(key)
            if contributor is None:
                contributor = known[key] = _new_contributor(person)
            link = _link(contributor, person.link)
            assignments.append(EpisodeContributor(contributor=contributor, role=role, link=link))
        episode.contributor_assignments = assignments
        episode.save_revision(user=editor).publish(user=editor)
        for transcript in Transcript.objects.filter(audio=episode.podcast_audio_id):
            _name_speakers(transcript, pk)


def _new_contributor(person: Person) -> Contributor:
    name = " ".join(person.name[:128].split())
    base = slugify(name)[:40] or "person"
    taken = set(Contributor.objects.filter(slug__startswith=base).values_list("slug", flat=True))
    slug, number = base, 2
    while slug in taken:
        slug, number = f"{base}-{number}", number + 1
    return Contributor.objects.create(display_name=name, slug=slug, default_role=person.role)


def _link(contributor: Contributor, url: str) -> ContributorLink | None:
    try:
        URLValidator(schemes=["http", "https"])(url)
    except ValidationError:
        return None
    if len(url) > 500:
        return None
    links = ContributorLink.objects.filter(contributor=contributor)
    parts = urlsplit(url)
    service = SERVICES.get((parts.hostname or "").removeprefix("www."), ContributorLink.SERVICE_WEBSITE)
    if service == ContributorLink.SERVICE_WEBSITE and parts.path.startswith("/@"):
        service = ContributorLink.SERVICE_MASTODON
    return links.filter(url=url).first() or ContributorLink.objects.create(
        contributor=contributor, url=url, service=service, sort_order=links.count()
    )


def _without_picture(sources: Iterable[FeedEpisode]) -> list[Person]:
    """Everybody whose picture is in the feed but not here, with the newest one."""
    known, found = _known_people(), {}
    for source in sources:
        for person in source.people:
            contributor = known.get(_key(person.name))
            if person.image_url and person.role in ROLES and contributor and contributor.avatar_id is None:
                found.setdefault(_key(person.name), person)
    return list(found.values())


def _add_picture(old_host: OldHost, person: Person, editor: AbstractUser | None) -> None:
    try:
        picture = old_host.ask("pictures", load_image, person.image_url, slugify(person.name)[:40] or "person")
    except ValueError as error:
        raise NotTaken(str(error)) from error
    with stop_waits(), transaction.atomic():
        known = _known_people().get(_key(person.name))
        contributor = known and Contributor.objects.select_for_update().filter(pk=known.pk, avatar=None).first()
        if not contributor:
            return  # the customer was faster
        image = get_image_model()(title=contributor.display_name, uploaded_by_user=editor)
        image.file = ImageFile(picture, picture.name)
        image.save()
        contributor.avatar = image
        contributor.save(update_fields=["avatar"])


# CHAPTERS
# ----------------------------------------------------------------------------
def _add_chapters(old_host: OldHost, source: FeedEpisode, audio: Audio) -> None:
    if "chapters" not in source.extras or audio.chaptermarks.exists():
        return
    chapters = source.chapters
    if source.chapters_url:
        try:
            # The file has the links, which many feeds leave out.
            chapters = old_host.ask("chapters", read_chapters, source.chapters_url) or chapters
        except FeedError:
            if not chapters:
                raise
    marks = {mark.start: mark for chapter in reversed(chapters) if (mark := _mark(chapter, audio))}
    if chapters and not marks:
        raise NotTaken("The file with the chapters cannot be read.")
    with stop_waits(), transaction.atomic():
        Audio.objects.select_for_update().get(pk=audio.pk)
        if not audio.chaptermarks.exists():  # the customer may have been faster
            ChapterMark.objects.sync_chaptermarks(audio, list(marks.values()))


def _mark(chapter: Chapter, audio: Audio) -> ChapterMark | None:
    if chapter.start >= 24 * 60 * 60:  # stored as a time of the day
        return None
    start = (datetime.min + timedelta(seconds=chapter.start)).time()
    link = chapter.link if len(chapter.link) <= 2000 else ""
    return ChapterMark(audio=audio, start=start, title=chapter.title[:255], link=link or None)


# TRANSCRIPTS
# ----------------------------------------------------------------------------
def _add_transcript(old_host: OldHost, source: FeedEpisode, audio: Audio, pk: int) -> None:
    if not source.transcripts or Transcript.objects.filter(audio=audio).exists():
        return
    usable = [transcript for transcript in source.transcripts if transcript.has_times]
    usable.sort(key=lambda transcript: [*TRANSCRIPT_TYPES, transcript.type].index(transcript.type))
    if not usable:
        raise NotTaken("The old host only offers it without times.")
    problem: Exception | None = None
    for transcript in usable:
        try:
            artifacts = _load_transcript(old_host, transcript.url)
            break
        except (FeedError, NotTaken) as error:
            problem = problem or error  # that of the best format
    else:
        assert problem is not None
        raise problem
    with stop_waits():
        _store_transcript(audio, artifacts, pk)


def _load_transcript(old_host: OldHost, url: str) -> dict[str, bytes]:
    def load() -> bytes:
        content = io.BytesIO()
        download(url, content, max_bytes=MAX_STORED_TRANSCRIPT_JSON_BYTES, seconds=TRANSCRIPT_SECONDS)
        return content.getvalue()

    try:
        return write_artifacts(read_transcript(old_host.ask("transcripts", load)))
    except TranscriptArtifactError as error:
        raise NotTaken("The file cannot be read.") from error


def _store_transcript(audio: Audio, artifacts: dict[str, bytes], pk: int) -> None:
    transcript = Transcript(audio=audio)
    stored = []
    try:
        for field, content in artifacts.items():
            file = getattr(transcript, field)
            # Nobody can guess the name: the file has the names of speakers that the site does not show.
            file.save(f"{uuid4().hex}.{'vtt' if field == 'vtt' else 'json'}", ContentFile(content), save=False)
            stored.append(file)
        with transaction.atomic():
            transcript.save(sync_speaker_mappings=True)
            _name_speakers(transcript, pk)
    except BaseException:
        if transcript.pk is None or not Transcript.objects.filter(pk=transcript.pk).exists():
            for file in stored:
                file.storage.delete(file.name)
        raise


def _name_speakers(transcript: Transcript, pk: int) -> None:
    """Transcripts often have only the first name. Without a person of the episode, a name stays invisible."""
    people = {assignment.contributor for assignment in Episode.objects.get(pk=pk).visible_contributor_assignments}
    decisions = []
    for mapping in transcript.speaker_mappings.filter(active=True, contributor=None, display_name=""):
        label = _key(mapping.speaker_label)
        named = [person for person in people if _key(person.display_name).startswith(f"{label} ")]
        if len(named) == 1:
            decisions.append(SpeakerMappingDecision(mapping, named[0], ""))
    record_speaker_mapping_decisions(decisions)
