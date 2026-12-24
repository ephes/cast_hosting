"""Downloads that only reach public addresses and stay within a size and a time.

The addresses come from strangers: from a form or out of a feed. Every host is
resolved once, all of its addresses are checked, and the connection goes to
exactly these addresses. Redirects take the same way.
"""

import http.client
import ipaddress
import socket
import ssl
import string
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import BinaryIO, Self
from urllib.parse import quote, urljoin, urlsplit

USER_AGENT = "podcast-feed-reader/0.1 (+https://github.com/ephes/cast_hosting)"
MAX_REDIRECTS = 10  # tracking services are often chained
IDLE_SECONDS = 30  # longest silence of a server
CHUNK_BYTES = 256 * 1024
MAX_URL_LENGTH = 4096


class FeedError(Exception):
    """A feed or a file cannot be read. The text is one sentence for the customer.

    ``code`` is for programs: ``invalid_address``, ``unsafe_address``,
    ``unreachable``, ``too_large``, ``timeout``, ``not_a_feed`` or ``not_chapters``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Download:
    url: str  # after all redirects
    content_type: str
    size: int


def download(url: str, output: BinaryIO, *, max_bytes: int, seconds: float) -> Download:
    """Write the content of a public http(s) address to ``output``."""
    with _Deadline(seconds) as deadline:
        for _ in range(MAX_REDIRECTS + 1):
            host, response = _request(url, deadline)
            with response:
                if response.status in {301, 302, 303, 307, 308}:
                    # http.client reads headers as Latin-1; keep the bytes that were sent.
                    target = quote(response.headers.get("Location", ""), safe=string.punctuation, encoding="latin-1")
                    if not target:
                        raise FeedError("unreachable", f"{host} redirects without an address.")
                    url = _join(url, target)
                    continue
                if response.status != 200:
                    raise FeedError("unreachable", f"{host} answers with the error {response.status}.")
                size = _copy_body(host, response, output, max_bytes, deadline)
                return Download(url, response.headers.get_content_type(), size)
        raise FeedError("unreachable", f"{host} redirects too often.")


def _join(base: str, target: str) -> str:
    try:
        return urljoin(base, target)
    except ValueError:
        raise FeedError("invalid_address", "A redirect leads to an invalid address.") from None


class _Deadline:
    """Ends the connection when the time is up, even while a server sends single bytes."""

    def __init__(self, seconds: float) -> None:
        self.expired = False
        self._end = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True

    def __enter__(self) -> Self:
        self._timer.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._timer.cancel()
        with self._lock:
            if self._socket is not None:
                self._socket.close()

    def timeout(self) -> float:
        """The longest time that the next step may take."""
        left = self._end - time.monotonic()
        if self.expired or left <= 0:
            raise TimeoutError
        return min(IDLE_SECONDS, left)

    def watch(self, connection: socket.socket) -> None:
        # A second handle on the connection: closing that of a running read is not safe.
        with self._lock:
            if self._socket is not None:
                self._socket.close()
            self._socket = connection.dup()
        self.timeout()

    def _expire(self) -> None:
        with self._lock:
            self.expired = True
            if self._socket is not None:
                with suppress(OSError):
                    self._socket.shutdown(socket.SHUT_RDWR)

    def error(self, host: str, problem: Exception) -> FeedError:
        if self.expired or isinstance(problem, TimeoutError):
            return FeedError("timeout", f"{host} takes too long to answer.")
        if isinstance(problem, ssl.SSLCertVerificationError):
            return FeedError("unreachable", f"The certificate of {host} is not valid.")
        return FeedError("unreachable", f"The connection to {host} failed.")


def _request(url: str, deadline: _Deadline) -> tuple[str, http.client.HTTPResponse]:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode("ascii")
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        host = ""
    if not host or parts.scheme not in {"http", "https"} or len(url) > MAX_URL_LENGTH:
        raise FeedError("invalid_address", "This is not a complete address with http:// or https://.")
    target = quote(parts.path or "/", safe=string.punctuation)
    if parts.query:
        target += "?" + quote(parts.query, safe=string.punctuation)

    raw = None
    try:
        raw = _connect(host, port, deadline)
        deadline.watch(raw)
        connection: http.client.HTTPConnection
        if parts.scheme == "https":
            connection = http.client.HTTPSConnection(host, port)
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        else:
            connection = http.client.HTTPConnection(host, port)
        connection.sock = raw
        connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Connection": "close"})
        return host, connection.getresponse()
    except (OSError, http.client.HTTPException) as problem:
        raise deadline.error(host, problem) from problem
    finally:
        if raw is not None:
            raw.close()  # the response keeps its own hold on the connection


def _connect(host: str, port: int, deadline: _Deadline) -> socket.socket:
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as problem:
        raise FeedError("unreachable", f"The address {host} does not exist.") from problem
    addresses = [entry[4][0] for entry in found]
    if not addresses or not all(_is_public(str(address)) for address in addresses):
        raise FeedError("unsafe_address", f"{host} is not a public address.")
    for address in addresses[:-1]:
        with suppress(OSError):  # for example IPv6 on a host that only has IPv4
            return socket.create_connection((address, port), deadline.timeout())
    return socket.create_connection((addresses[-1], port), deadline.timeout())


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            return False  # leads to any IPv4 address
        elif ip.is_site_local:
            return False
    # Reserved includes 64:ff9b::/96, which also leads to any IPv4 address.
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _copy_body(
    host: str, response: http.client.HTTPResponse, output: BinaryIO, max_bytes: int, deadline: _Deadline
) -> int:
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise FeedError("unreachable", f"{host} only sends compressed content.")
    too_large = FeedError("too_large", f"The file from {host} is larger than {max_bytes // 1024**2} MB.")
    if (response.length or 0) > max_bytes:
        raise too_large
    size = 0
    while chunk := _read(host, response, deadline):
        size += len(chunk)
        if size > max_bytes:
            raise too_large
        output.write(chunk)
    return size


def _read(host: str, response: http.client.HTTPResponse, deadline: _Deadline) -> bytes:
    try:
        deadline.timeout()
        chunk = response.read1(CHUNK_BYTES)
        deadline.timeout()
        if not chunk and response.length:
            raise http.client.IncompleteRead(b"", response.length)
        return chunk
    except (OSError, ValueError, http.client.HTTPException) as problem:
        raise deadline.error(host, problem) from problem
