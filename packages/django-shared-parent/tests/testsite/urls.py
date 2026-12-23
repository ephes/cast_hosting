"""``/run/`` stands for a taken-over site: it runs any code in the very process that answers its visitors."""

import contextlib
import io
import os
import time
import traceback

from django.conf import settings
from django.contrib.sites.models import Site
from django.core.signing import dumps
from django.http import HttpRequest, HttpResponse
from django.urls import path


def home(request: HttpRequest) -> HttpResponse:
    name = Site.objects.get_current().name
    return HttpResponse(f"{settings.SITE_NAME} {name} {dumps(1).partition(':')[0]} {os.getpid()}")


def slow(request: HttpRequest) -> HttpResponse:
    time.sleep(float(request.GET["seconds"]))
    return home(request)


def run(request: HttpRequest) -> HttpResponse:
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        try:
            exec(request.body.decode(), {"request": request})
        except Exception:
            traceback.print_exc(file=printed)
    return HttpResponse(printed.getvalue())


urlpatterns = [path("", home), path("slow/", slow), path("run/", run)]
