import posixpath
import re
from typing import BinaryIO

from cast.audio_access import prevent_private_media_caching
from cast.views.defaults import page_not_found
from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.views.decorators.http import require_safe
from django.views.static import serve
from wagtail.models import Site

from .media_access import is_for_everybody

# At most the 20 digits of a 64 bit number: Python refuses to read very long ones. Whoever sends more gets all of it.
BYTE_RANGE = re.compile(r"bytes=(\d{0,20})-(\d{0,20})", re.ASCII)


@require_safe
def health(request: HttpRequest) -> HttpResponse:
    """Answer 200 when the site runs and its database can be read."""
    Site.objects.exists()
    return HttpResponse("ok", content_type="text/plain", headers={"Cache-Control": "no-store"})


@require_safe
def media(request: HttpRequest, path: str) -> HttpResponseBase:
    """Serve a locally stored file to those who may have it."""
    # Below "/", so that nothing like ".." is left: the database and the disk have to be asked for the same name.
    name = posixpath.normpath(f"/{path}").lstrip("/")
    try:
        if name.startswith("documents/"):
            raise Http404  # Wagtail's own view delivers documents, because a collection may be private
        for_everybody = is_for_everybody(request, name)
        response = serve_file(request, name)
    except Http404:
        # The same answer for every reason. Nobody may keep it: the file can be public in the next moment.
        response, for_everybody = page_not_found(request, Http404()), False
    return response if for_everybody else prevent_private_media_caching(response, granting_page=None)


def serve_file(request: HttpRequest, path: str) -> HttpResponseBase:
    """Serve a file, also in parts.

    Safari plays audio only from a server that answers byte ranges, and no
    browser can jump to a position without them. Django does not support them.
    """
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    if not isinstance(response, FileResponse):
        return response
    response.headers["Accept-Ranges"] = "bytes"

    wanted = BYTE_RANGE.fullmatch(request.headers.get("Range", ""))
    if wanted is None or not any(wanted.groups()):
        return response
    if request.headers.get("If-Range", response.headers["Last-Modified"]) != response.headers["Last-Modified"]:
        return response  # the client holds parts of an older file

    size = int(response.headers["Content-Length"])
    first, last = wanted.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
        if last and int(last) < start:
            return response  # not a valid range
    else:
        start = max(size - int(last), 0)
        end = size - 1
    if start > end:
        response.file_to_stream.close()
        return HttpResponse(status=416, headers={"Content-Range": f"bytes */{size}"})

    file = response.file_to_stream
    file.seek(start)
    response.streaming_content = Part(file, end - start + 1)
    response.status_code = 206
    response.headers["Content-Length"] = str(end - start + 1)
    response.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return response


class Part:
    """The next ``length`` bytes of an open file, still a file for the server, which sends it by itself.

    Positions are those in the whole file, as they are for its descriptor.
    """

    def __init__(self, file: BinaryIO, length: int) -> None:
        self.file, self.end = file, file.tell() + length
        self.fileno, self.close, self.seek, self.tell = file.fileno, file.close, file.seek, file.tell

    def read(self, size: int = -1) -> bytes:
        left = max(self.end - self.tell(), 0)
        return self.file.read(left if size < 0 else min(size, left))
