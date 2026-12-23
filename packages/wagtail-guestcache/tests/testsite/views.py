"""Views that say everything they learn about the visitor, and misbehave on demand."""

import itertools
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.middleware.csrf import get_token

rendered = itertools.count(1)
during_slow: list[Callable[[], None]] = []


def everything(request: HttpRequest) -> str:
    return " ".join(
        [
            f"[{next(rendered)}]",
            f"user={request.user}",
            f"session={dict(request.session)}",
            f"cookies={request.COOKIES}",
            f"address={request.build_absolute_uri()}",
            f"meta={sorted((k, str(v)) for k, v in request.META.items() if not k.startswith('wsgi.'))}",
        ]
    )


def with_cookie(request: HttpRequest) -> HttpResponse:
    response = HttpResponse("x")
    response.set_cookie("a", "1")
    return response


ODD_ANSWERS = {
    "cookie": with_cookie,
    "cookie-header": lambda request: HttpResponse("x", headers={"Set-Cookie": "a=1"}),
    "private": lambda request: HttpResponse("x", headers={"Cache-Control": "private"}),
    "no-store": lambda request: HttpResponse("x", headers={"Cache-Control": "max-age=5, no-store"}),
    "nonce": lambda request: HttpResponse("x", headers={"Content-Security-Policy": "script-src 'nonce-abc'"}),
    "vary": lambda request: HttpResponse(request.headers.get("Accept", "nothing"), headers={"Vary": "Accept"}),
    "vary-all": lambda request: HttpResponse("x", headers={"Vary": "*"}),
    "error": lambda request: HttpResponse("x", status=500),
    "redirect": lambda request: HttpResponse(status=302, headers={"Location": "/"}),
    "stream": lambda request: StreamingHttpResponse(iter(["x"])),
    "token": lambda request: HttpResponse(get_token(request)),
    "max-age": lambda request: HttpResponse("x", headers={"Cache-Control": "max-age=300", "ETag": '"own"'}),
}


def probe(request: HttpRequest) -> HttpResponse:
    if (odd := request.GET.get("tag")) in ODD_ANSWERS:
        response = ODD_ANSWERS[odd](request)
        response["X-Rendered"] = str(next(rendered))
        return response
    return HttpResponse(everything(request))


def slow(request: HttpRequest) -> HttpResponse:
    from .models import Setting

    text = " ".join(Setting.objects.values_list("name", flat=True))
    while during_slow:
        during_slow.pop()()
    return HttpResponse(f"[{next(rendered)}] {text}")


def send(request: HttpRequest) -> HttpResponse:
    return HttpResponse("sent")
