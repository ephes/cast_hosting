"""Answers guests from memory.

    MIDDLEWARE = [
        "django.middleware.security.SecurityMiddleware",
        "whitenoise.middleware.WhiteNoiseMiddleware",
        "guestcache.middleware.GuestCache",              # before everything that looks at the visitor
        "django.contrib.sessions.middleware.SessionMiddleware",
        ...

A page for guests is rendered from a request of its own that holds nothing about the visitor. What is not
there cannot get into the page, whatever a template does. The key of the page is everything that is there.
"""

import gzip
import hashlib
import io
import re
from collections.abc import Callable

from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed
from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpRequest, HttpResponse, HttpResponseBase, QueryDict
from django.urls import Resolver404, resolve
from django.utils.cache import get_conditional_response, patch_vary_headers
from django.utils.http import split_header_value
from django.utils.translation import get_language_from_request

from .changes import Unavailable
from .conf import Names, config
from .store import OVERHEAD, Entry, Store

GetResponse = Callable[[HttpRequest], HttpResponseBase]

STATUSES = {200, 301, 404, 410}
# Of the server, not of the visitor.
SERVER = ("wsgi.version", "wsgi.errors", "wsgi.multithread", "wsgi.multiprocess", "wsgi.run_once")
ADDRESS = ("wsgi.url_scheme", "SERVER_NAME", "SERVER_PORT")
ACCEPTS_GZIP = re.compile(r"\bgzip\b(?!\s*;\s*q=0(\.0*)?\s*(,|$))")


class NotShared(Exception):
    """The answer belongs to this visitor alone. The text says why, for the log."""


class GuestCache:
    def __init__(self, get_response: GetResponse) -> None:
        if not config()["ENABLED"]:
            raise MiddlewareNotUsed
        self.get_response = get_response
        self.store = Store()
        self.views = config()["VIEWS"]
        self.params, self.ignored_params = config()["PARAMS"], Names(config()["IGNORED_PARAMS"])
        self.empty_params = config()["EMPTY_PARAMS"]
        self.headers, self.ignored_headers = config()["HEADERS"], Names(config()["IGNORED_HEADERS"])
        self.ignored_cookies = Names(config()["IGNORED_COOKIES"])
        # Headers that make up the address of the page; Django reads the others only if the settings say so.
        self.address_headers = {"HTTP_HOST"}
        if settings.SECURE_PROXY_SSL_HEADER:
            self.address_headers.add(settings.SECURE_PROXY_SSL_HEADER[0])
        if settings.USE_X_FORWARDED_HOST:
            self.address_headers.add("HTTP_X_FORWARDED_HOST")
        if settings.USE_X_FORWARDED_PORT:
            self.address_headers.add("HTTP_X_FORWARDED_PORT")
        self.by_language = "django.middleware.locale.LocaleMiddleware" in settings.MIDDLEWARE
        # What an answer may depend on: these are no part of the visitor or part of the key.
        self.known_vary = {"HTTP_COOKIE", "HTTP_ACCEPT_ENCODING", *self.headers}
        if self.by_language:
            self.known_vary.add("HTTP_ACCEPT_LANGUAGE")

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        try:
            guest, key = self.guest_request(request)
            entry, generation = self.store.look(key)
            if entry is not None:
                self.store.count("hit")
                return self.answer(request, entry, "hit")
            if not self.is_shared_view(guest):
                raise NotShared("view")
        except NotShared as reason:
            self.store.count(f"pass {reason}")
            return self.get_response(request)
        except Unavailable:
            self.store.count("pass unavailable")
            return self.get_response(request)

        response = self.get_response(guest)
        if self.is_personal(request, guest, response):
            self.store.count("pass personal")
            return self.get_response(request)
        if not self.is_shareable(guest, response):
            self.store.count(f"pass answer {response.status_code}")
            return response
        entry = self.entry(guest, response)
        self.store.keep(key, entry, generation)
        self.store.count("miss")
        return self.answer(request, entry, "miss")

    # THE REQUEST

    def guest_request(self, request: HttpRequest) -> tuple[WSGIRequest, tuple]:
        """The same request without the visitor, and the key of its page: all that is left of the request."""
        # Wagtail sends drafts for the preview through the middleware with a made-up request; its input is text.
        if not isinstance(request, WSGIRequest) or isinstance(request.META["wsgi.input"], io.TextIOBase):
            raise NotShared("made-up request")
        meta = request.META
        if request.method not in ("GET", "HEAD") or meta.get("CONTENT_LENGTH") not in (None, "", "0"):
            raise NotShared("method")
        if meta.get("REMOTE_USER"):
            raise NotShared("login")
        self.check_cookies(meta.get("HTTP_COOKIE", ""))

        address = {name: str(meta[name]) for name in ADDRESS if name in meta}
        # Django has replaced both by their decoded text, which is not what it expects from a server.
        address["SCRIPT_NAME"] = meta["SCRIPT_NAME"].encode().decode("latin-1")
        address["PATH_INFO"] = request.path_info.encode().decode("latin-1")
        address["QUERY_STRING"] = self.shared_query(request.GET)
        for name, value in meta.items():
            if not name.startswith("HTTP_") or name == "HTTP_COOKIE":
                continue
            if name in self.address_headers or value in self.headers.get(name, ()):
                address[name] = value
            elif name in self.headers or name not in self.ignored_headers:
                raise NotShared(f"header {name}")
        if self.by_language:
            address["HTTP_ACCEPT_LANGUAGE"] = get_language_from_request(request)

        guest = WSGIRequest(
            {
                **{name: meta[name] for name in SERVER if name in meta},
                "wsgi.input": io.BytesIO(),
                "REQUEST_METHOD": "GET",
                "SERVER_PROTOCOL": "HTTP/1.1",
                "REMOTE_ADDR": "0.0.0.0",  # not a local address, those may see more
                **address,
            }
        )
        # Middleware before this one may have left something on the request that belongs to the visitor.
        for name in vars(request).keys() - vars(guest).keys():
            if name == "urlconf":
                guest.urlconf = request.urlconf
            elif not hasattr(WSGIRequest, name) and name != "_dont_enforce_csrf_checks":  # Django's test client
                raise NotShared(f"attribute {name}")
        guest.is_guest_page = True
        return guest, (getattr(guest, "urlconf", None), *sorted(address.items()))

    def check_cookies(self, header: str) -> None:
        # Parsers disagree about broken headers, so the name of the session cookie must not appear anywhere.
        names = [part.partition("=")[0].strip() for part in header.split(";") if part.strip()]
        if settings.SESSION_COOKIE_NAME in header or any(name not in self.ignored_cookies for name in names):
            raise NotShared("cookie")

    def shared_query(self, params: QueryDict) -> str:
        shared = QueryDict(mutable=True)
        for name in sorted(params):
            values = params.getlist(name)  # in the order of the address, because the last one counts
            if name in self.params:
                shared.setlist(name, values)
            elif name not in self.ignored_params and not (name in self.empty_params and not any(values)):
                raise NotShared("query")
        return shared.urlencode()

    def is_shared_view(self, guest: WSGIRequest) -> bool:
        try:
            return resolve(guest.path_info, getattr(guest, "urlconf", None)).view_name in self.views
        except Resolver404:
            return False

    # THE ANSWER

    @staticmethod
    def vary(response: HttpResponseBase) -> set[str]:
        """Names of the headers that the answer depends on, written as in the request."""
        return {f"HTTP_{name.upper().replace('-', '_')}" for name in split_header_value(response.get("Vary", ""))}

    def is_personal(self, request: HttpRequest, guest: WSGIRequest, response: HttpResponseBase) -> bool:
        """The view answers each visitor differently, so this one has to ask again as who they are."""
        control = {part.partition("=")[0].lower() for part in split_header_value(response.get("Cache-Control", ""))}
        return (
            bool(response.cookies)
            or response.has_header("Set-Cookie")
            or not control.isdisjoint({"private", "no-store", "no-cache"})
            # It depends on something that this visitor sent and that we took away.
            or any(name in request.META for name in self.vary(response) - self.known_vary - guest.META.keys())
        )

    def is_shareable(self, guest: WSGIRequest, response: HttpResponseBase) -> bool:
        policies = (response.get(f"Content-Security-Policy{kind}", "") for kind in ("", "-Report-Only"))
        return (
            response.status_code in STATUSES
            # Only answers of the view itself, not of something in front of it.
            and guest.resolver_match is not None
            and guest.resolver_match.view_name in self.views
            and not response.streaming
            and not response.has_header("Content-Encoding")
            and self.vary(response) <= self.known_vary
            and not any("'nonce-" in policy for policy in policies)
        )

    @staticmethod
    def entry(guest: WSGIRequest, response: HttpResponse) -> Entry:
        body = gzip.compress(response.content, 6, mtime=0)
        headers = {n.lower(): (n, v) for n, v in response.items() if n.lower() not in ("expires", "content-length")}
        # Browsers may keep the page, but ask every time whether it is still right, also where the view allowed
        # some minutes. A page that was taken away shall be gone, and the answer to this question costs little.
        headers["cache-control"] = ("Cache-Control", "no-cache")
        # Weak, because it belongs to the packed and to the plain body.
        digest = hashlib.md5(response.content, usedforsecurity=False).hexdigest()
        headers["etag"] = ("ETag", "W/" + response.get("ETag", f'"{digest}"').removeprefix("W/"))
        size = len(body) + sum(len(name) + len(value) for name, value in headers.values()) + OVERHEAD
        return Entry(response.status_code, tuple(headers.values()), body, getattr(guest, "guest_page_id", None), size)

    @staticmethod
    def answer(request: HttpRequest, entry: Entry, source: str) -> HttpResponseBase:
        packed = ACCEPTS_GZIP.search(request.META.get("HTTP_ACCEPT_ENCODING", "")) is not None
        body = entry.body if packed else gzip.decompress(entry.body)
        response = HttpResponse(body, status=entry.status, headers=dict(entry.headers))
        response["Content-Length"] = str(len(body))
        if packed:
            response["Content-Encoding"] = "gzip"
        patch_vary_headers(response, ["Accept-Encoding"])
        response = get_conditional_response(request, etag=response["ETag"], response=response)
        response["X-Guestcache"] = source
        return response
