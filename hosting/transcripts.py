"""Transcripts from Voxhelm: a click in the CMS only queues them, short runs of ``run_transcripts`` do the rest.

django-cast knows how to upload an audio, submit its job and take over the result. Here is what a host of many
sites adds: one job at a time, limits for a day, patience while Voxhelm cannot be reached, and sentences that a
customer understands. Django's database task of an attempt is its place in the queue. It stays until the attempt
has ended, so nothing is lost when a run is stopped, and its ``run_after`` says when the next run has something to do.

While a run waits for Voxhelm, the site goes on: somebody replaces the audio, sends a finished transcript or starts
again. So a run changes an order only as long as it is what the run knows, see ``Order.change``.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from cast.models import Audio, TranscriptGeneration
from cast.voxhelm import TERMINAL_JOB_STATES, VoxhelmClient, VoxhelmConnectionError, VoxhelmError
from cast.voxhelm.uploads import AudioUpload
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import QuerySet, Sum
from django.template.defaultfilters import floatformat
from django.utils import timezone
from django.utils.translation import gettext as _
from django_tasks.base import TaskResultStatus
from django_tasks_db.models import DBTaskResult

from .models import TranscriptJob

logger = logging.getLogger(__name__)

Status = TranscriptGeneration.Status
ATTEMPTS = 3  # to upload the audio and submit the job
SOON = timedelta(seconds=30)
AWAY = timedelta(minutes=5)
LATER = timedelta(hours=1)


@dataclass
class Order:
    row: DBTaskResult
    generation: TranscriptGeneration
    next_look: datetime | None = None

    @property
    def current(self) -> QuerySet[TranscriptGeneration]:
        """Empty as soon as the customer has deleted or replaced the audio or started again."""
        return TranscriptGeneration.objects.filter(pk=self.generation.pk, attempt_id=self.generation.attempt_id)

    @property
    def was_tried(self) -> bool:
        """An earlier run or this one has tried to hand it over."""
        return bool(self.row.worker_ids)

    @property
    def rows(self) -> QuerySet[DBTaskResult]:
        attempt = str(self.generation.attempt_id)
        return DBTaskResult.objects.filter(backend_name=self.row.backend_name, args_kwargs__kwargs__attempt_id=attempt)

    def change(self, **changes: object) -> bool:
        """Only if nobody else has changed it since this run looked at it; otherwise the order is over."""
        known = self.generation
        if self.current.filter(status=known.status, voxhelm_job_id=known.voxhelm_job_id).update(**changes):
            for name, value in changes.items():
                setattr(known, name, value)
            return True
        logger.info("The transcript of audio %s was ended or started again meanwhile.", known.audio_id)
        self.rows.delete()
        return False

    def wait(self, until: datetime, reason: str = "", **changes: object) -> None:
        """Django-cast shows the reason below the state."""
        # While it waits for a run nothing runs, whatever a run that was stopped has left.
        status = Status.RUNNING if self.generation.voxhelm_job_id else Status.QUEUED
        if not self.change(status=status, error_message=reason, completed_at=None, **changes):
            return
        self.next_look = until
        self.row.status, self.row.run_after = TaskResultStatus.READY, until
        self.row.save(update_fields=["status", "run_after"])
        self.rows.exclude(pk=self.row.pk).delete()  # django-cast's own next look

    def fail(self, reason: str) -> None:
        now = timezone.now()
        self.change(status=Status.FAILED, error_message=reason, completed_at=now, updated_at=now)
        self.rows.delete()


def open_orders() -> list[Order]:
    orders: dict[object, Order] = {}
    rows = DBTaskResult.objects.filter(backend_name="cast_transcripts").order_by("enqueued_at")
    for row in rows:
        task = row.args_kwargs
        generation = (
            TranscriptGeneration.objects.select_related("audio")
            .filter(pk=task["args"][0], attempt_id=task["kwargs"]["attempt_id"])
            .filter(status__in=TranscriptGeneration.ACTIVE_STATUSES)
            .first()
        )
        if generation is None or generation.attempt_id in orders:
            row.delete()
        else:
            orders[generation.attempt_id] = Order(row, generation)
    return list(orders.values())


def longest_hours() -> float:
    return min(settings.TRANSCRIPT_MAX_HOURS, settings.TRANSCRIPT_HOURS_PER_DAY)


def seconds_of(audio: Audio) -> int:
    """An unknown length counts as the longest that is allowed."""
    return round(audio.duration.total_seconds() if audio.duration else longest_hours() * 3600)


def midnight() -> datetime:
    return timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)


def place_of(generation: TranscriptGeneration) -> QuerySet[TranscriptJob]:
    """Counts a job before Voxhelm has it, because nobody knows if it does when the answer gets lost.

    The ``task_ref`` stands for the job until then. With the same one Voxhelm answers with the job that it already has.
    """
    return TranscriptJob.objects.filter(job_id=generation.task_ref)


def fits_into_today(audio: Audio) -> bool:
    today = TranscriptJob.objects.filter(started_at__gte=midnight())
    seconds = today.aggregate(sum=Sum("seconds"))["sum"] or 0
    return (
        today.count() < settings.TRANSCRIPTS_PER_DAY
        and seconds + seconds_of(audio) <= settings.TRANSCRIPT_HOURS_PER_DAY * 3600
    )


def is_away(error: Exception) -> bool:
    """Voxhelm or the computer behind its proxy does not answer, or asks for patience."""
    status = getattr(error, "status_code", None)
    return isinstance(error, VoxhelmConnectionError) or (status is not None and (status == 429 or status >= 500))


class Run:
    """One look at everything that is queued. Only one at a time, see the command."""

    def __init__(self, *, may_start: bool = True) -> None:
        self.may_start = may_start
        self.client: VoxhelmClient | None = None
        try:
            self.client = VoxhelmClient.from_settings()
        except ImproperlyConfigured as error:
            logger.error("Voxhelm is not configured: %s", error)
        self.reachable: bool | None = None
        self.tried: Order | None = None  # a run hands over one job at most

    def __call__(self) -> None:
        orders = open_orders()
        for order in orders:
            if order.generation.voxhelm_job_id:
                self.look_after(order)
        waiting = [order for order in orders if not order.generation.voxhelm_job_id]
        # First the one that Voxhelm may already have: its answer got lost, or its run was stopped.
        for order in sorted(waiting, key=lambda order: not order.was_tried):
            self.start(order)
            if order.was_tried and self.tried is None:
                self.tried = order

    # A JOB OF VOXHELM
    # ------------------------------------------------------------------------
    def look_after(self, order: Order) -> None:
        generation = order.generation
        self.count(generation)
        taken_up_again = generation.status == Status.QUEUED  # after it was interrupted
        if taken_up_again and not order.change(status=Status.RUNNING, started_at=timezone.now()):
            return
        state = "away"
        if self.client is not None:
            try:
                state = str(self.client.get_job(generation.voxhelm_job_id).get("state"))
            except VoxhelmError as error:
                if not is_away(error):
                    self.give_up(order, error)
                    return
                logger.warning("Voxhelm cannot be reached: %s", error)
        too_long = self.took_too_long(generation)
        kills_every_run = too_long and len(order.row.worker_ids) > ATTEMPTS
        if state in TERMINAL_JOB_STATES and not kills_every_run:
            self.work_on(order)
        elif too_long:
            logger.warning(
                "No transcript for audio %s, Voxhelm job %s: still %s after %s seconds",
                generation.audio_id,
                generation.voxhelm_job_id,
                state,
                settings.CAST_VOXHELM_POLL_TIMEOUT,
            )
            order.fail(self.too_slow())
        elif state == "away":
            order.wait(timezone.now() + AWAY, self.away())
        else:
            waits = _("It is waiting for a free computer and goes on by itself.")
            order.wait(timezone.now() + SOON, waits if state == "queued" else "")

    @staticmethod
    def took_too_long(generation: TranscriptGeneration) -> bool:
        started_at = generation.started_at or timezone.now()
        return timezone.now() - started_at >= timedelta(seconds=settings.CAST_VOXHELM_POLL_TIMEOUT)

    @staticmethod
    def count(generation: TranscriptGeneration) -> None:
        """For the limits of the day. A job that is taken up again counts once."""
        with transaction.atomic():
            TranscriptJob.objects.get_or_create(
                job_id=generation.voxhelm_job_id,
                defaults={"started_at": timezone.now(), "seconds": seconds_of(generation.audio)},
            )
            place_of(generation).delete()

    # THE NEXT ONE
    # ------------------------------------------------------------------------
    def start(self, order: Order) -> None:
        now = timezone.now()
        counted = place_of(order.generation).filter(started_at__gte=midnight()).exists()
        if refusal := self.refusal(order.generation.audio):
            order.fail(refusal)
        elif self.tried is not None or self.another_one_runs(order):
            text = _("Another transcript is being generated. This one begins after it by itself.")
            until = self.tried.next_look if self.tried is not None else None
            order.wait(until or now + SOON, text, updated_at=now)
        elif not counted and not fits_into_today(order.generation.audio):
            text = _(
                "The limit of today is reached: at most %(count)s transcripts and %(hours)s hours of audio in a day. "
                "It goes on by itself from tomorrow."
            ) % {
                "count": settings.TRANSCRIPTS_PER_DAY,
                "hours": floatformat(settings.TRANSCRIPT_HOURS_PER_DAY, -1),
            }
            order.wait(min(now + LATER, midnight() + timedelta(days=1)), text, updated_at=now)
        elif not counted and not self.may_start:
            text = _("Many transcripts were generated today. It goes on by itself, tomorrow at the latest.")
            order.wait(min(now + LATER, midnight() + timedelta(days=1)), text, updated_at=now)
        elif not self.is_reachable():
            if order.generation.is_stale:
                logger.warning("No transcript for audio %s: waited too long", order.generation.audio_id)
                order.fail(self.away_for_long())
            else:
                order.wait(now + AWAY, self.away())
        elif len(order.row.worker_ids) >= ATTEMPTS:
            logger.warning("The transcript of audio %s was interrupted too often.", order.generation.audio_id)
            order.fail(self.failed())
        else:
            self.work_on(order)

    @staticmethod
    def refusal(audio: Audio) -> str:
        """Why this audio never gets a transcript."""
        if seconds_of(audio) > longest_hours() * 3600:
            return _(
                "This recording is longer than %(hours)s hours, too long for a transcript at the click of a button. "
                "You can upload a transcript that you already have."
            ) % {"hours": floatformat(longest_hours(), -1)}
        try:
            AudioUpload.for_audio(audio, max_bytes=settings.CAST_VOXHELM_UPLOAD_MAX_BYTES)
        except VoxhelmError as error:
            return str(error)  # django-cast's own sentence about the file
        return ""

    @staticmethod
    def another_one_runs(order: Order) -> bool:
        others = TranscriptGeneration.objects.filter(status=Status.RUNNING).exclude(pk=order.generation.pk)
        return any(generation.is_active for generation in others)

    def is_reachable(self) -> bool:
        """Asked before an upload, which would take minutes to find out."""
        if self.reachable is None:
            self.reachable = False
            if self.client is not None:
                try:
                    self.client.request_json(method="GET", path="health")
                    self.reachable = True
                except VoxhelmError as error:
                    logger.warning("Voxhelm cannot be reached: %s", error)
        return self.reachable

    # DJANGO-CAST'S PART
    # ------------------------------------------------------------------------
    def work_on(self, order: Order) -> None:
        """Upload the audio and submit its job, or take over the result."""
        order.row.claim("run_transcripts")
        place, was_open = place_of(order.generation), False
        if not order.generation.voxhelm_job_id:
            was_open = place.exists()  # an earlier answer got lost
            TranscriptJob.objects.update_or_create(
                job_id=order.generation.task_ref,
                defaults={"started_at": timezone.now(), "seconds": seconds_of(order.generation.audio)},
            )
        task, failure = order.row.args_kwargs, None
        try:
            order.row.task.call(*task["args"], **task["kwargs"])
        except Exception as error:
            failure = error
        generation = order.current.select_related("audio").first()
        if generation is None:
            order.rows.delete()
            return
        order.generation = generation
        refused = failure is not None and not is_away(failure) and not was_open
        if generation.voxhelm_job_id:
            self.count(generation)
            place.delete()  # django-cast may have changed the task_ref
        elif refused or not generation.voxhelm_upload:  # django-cast notes the upload before it submits the job
            place.delete()
        # Whoever ends an order gives it another attempt_id, see above. If not, at least django-cast raises its own
        # failures, and this one is none.
        if generation.status == Status.SUCCEEDED or (failure is None and generation.status == Status.FAILED):
            order.rows.delete()
        elif failure is None:
            order.wait(timezone.now() + SOON)
        elif is_away(failure) and self.may_try_again(order):
            order.wait(timezone.now() + AWAY, self.away())
        else:
            self.give_up(order, failure)

    def may_try_again(self, order: Order) -> bool:
        if order.generation.voxhelm_job_id:
            return not self.took_too_long(order.generation)
        return len(order.row.worker_ids) < ATTEMPTS

    def give_up(self, order: Order, error: Exception) -> None:
        """The details are for the log, the customer cannot do anything with them."""
        logger.warning(
            "No transcript for audio %s, Voxhelm job %s: %s: %s",
            order.generation.audio_id,
            order.generation.voxhelm_job_id or "-",
            type(error).__name__,
            error,
        )
        order.fail(self.away_for_long() if is_away(error) else self.failed())

    # SENTENCES
    # ------------------------------------------------------------------------
    @staticmethod
    def away() -> str:
        return _(
            "The computers for transcripts cannot be reached at the moment. It goes on by itself when they return."
        )

    @staticmethod
    def away_for_long() -> str:
        return _("The computers for transcripts could not be reached. Please try again later.")

    @staticmethod
    def failed() -> str:
        return _("The transcript could not be generated. Please try again; if it happens again, write to us.")

    @staticmethod
    def too_slow() -> str:
        return _("The transcript was not ready after %(hours)s hours. Start it again: it goes on where it was.") % {
            "hours": floatformat(settings.CAST_VOXHELM_POLL_TIMEOUT / 3600, -1)
        }
