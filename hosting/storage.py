"""Complete media addresses in feeds for files on the local disk.

Podcast apps need addresses with a host name, and django-cast writes the
address of the storage into the feed as it is. A MEDIA_URL with a host name is
no way out: django-cast would then read every uploaded file through the public
website instead of from the disk.
"""

from collections.abc import Callable
from contextvars import ContextVar

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import HttpRequest, HttpResponse

_in_feed: ContextVar[bool] = ContextVar("in_feed", default=False)


class LocalMediaStorage(FileSystemStorage):
    def url(self, name: str | None) -> str:
        url = super().url(name)
        return f"{settings.SITE_URL}{url}" if _in_feed.get() else url


def feed_media_middleware(get_response: Callable[[HttpRequest], HttpResponse]) -> Callable:
    def middleware(request: HttpRequest) -> HttpResponse:
        # /show/feed/rss.xml, /show/feed/podcast/mp3/rss.xml and the same with atom.xml
        token = _in_feed.set("/feed/" in request.path_info and request.path_info.endswith(".xml"))
        try:
            return get_response(request)
        finally:
            _in_feed.reset(token)

    return middleware
