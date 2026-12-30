import tempfile
import time
from typing import Any

from cast.conversion import look_after_jobs
from cast.mediahelm import is_configured
from cast.models.conversion_job import ConversionJob
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Min
from django.utils import timezone
from django_tasks.base import TaskResultStatus
from django_tasks_db.management.commands.db_worker import Worker
from django_tasks_db.models import DBTaskResult, get_date_max

from hosting.package_format import PackageError, one_at_a_time, work_directory

# Seconds that a run waits for the next look of django-cast. The looks at a photo come after 1, 1.5, 2.3 ... seconds,
# so one run brings it to its end. When they become rarer, a video takes long or nobody is there to convert.
PATIENCE = 10
# Then the next site gets its turn. What is left goes on in the next run.
RUN_SECONDS = 300


class Command(BaseCommand):
    help = "Send photos and videos to Mediahelm, fetch what is ready, and end. docs/deployment.md has the details."

    def handle(self, *args: Any, **options: Any) -> None:
        if not is_configured():
            return  # and leave the orders for the day when it is again
        try:
            # A converted video can be large, and /tmp is often in memory.
            tempfile.tempdir = str(work_directory(""))
            with one_at_a_time("tmp/conversions.lock"):
                run()
        except PackageError:
            self.stdout.write("Another run is still at work.")


def run() -> None:
    """Do what django-cast has queued, one task after the other, until nothing is due soon."""
    orders = DBTaskResult.objects.filter(backend_name=settings.CAST_RENDITION_TASK_BACKEND)
    # What is not READY has ended, or its run was killed. Django-cast orders the latter again.
    orders.exclude(status=TaskResultStatus.READY).delete()
    worker = Worker(
        queue_names=["*"],
        interval=0,
        batch=True,
        backend_name=settings.CAST_RENDITION_TASK_BACKEND,
        startup_delay=False,
        max_tasks=0,
        worker_id="run_conversions",
    )
    worker.configure_signals()  # a stop lets the present task end
    end = time.monotonic() + RUN_SECONDS
    while worker.running and (pause := seconds_until_the_next()) is not None and pause <= PATIENCE:
        if time.monotonic() + pause >= end:
            break
        time.sleep(pause)
        worker.max_tasks += 1
        worker.run()
    orders.exclude(status=TaskResultStatus.READY).delete()
    forget_what_is_over()


def forget_what_is_over() -> None:
    """Each look of django-cast queues one more for ten minutes later, in case it dies. Without this the server would
    start a run for each of them.

    First the tasks, then the jobs: an order that arrives meanwhile has its job before its task.
    """
    tasks = DBTaskResult.objects.filter(
        backend_name=settings.CAST_RENDITION_TASK_BACKEND,
        status=TaskResultStatus.READY,
        task_path=look_after_jobs.module_path,
    )
    looks = {pk: arguments["args"][0] for pk, arguments in tasks.values_list("pk", "args_kwargs")}
    needed = {str(run) for run in ConversionJob.objects.values_list("run", flat=True)}
    tasks.filter(pk__in=[pk for pk, run in looks.items() if run not in needed]).delete()


def seconds_until_the_next() -> float | None:
    waiting = DBTaskResult.objects.filter(
        backend_name=settings.CAST_RENDITION_TASK_BACKEND, status=TaskResultStatus.READY
    )
    if waiting.filter(run_after=get_date_max()).exists():  # at once
        return 0
    due = waiting.aggregate(first=Min("run_after"))["first"]
    return None if due is None else max(0.0, (due - timezone.now()).total_seconds())
