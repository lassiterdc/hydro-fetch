"""A local HTTP server for the transfer tests.

A test gives ``Server`` a ``respond(request) -> Answer`` function. The server records every
request it receives, and each ``Answer`` says what to send: a status, a body, headers, whether to
leave out the length or use the chunked form, how many bytes to send before breaking off, and how
long to wait before answering.

``S3View`` answers path-style S3 listing and download requests from a table of objects, and
``s3_error`` builds the XML body of an S3 error reply. ``Clock`` is a clock and sleep pair the
test sets, so a pause is observed without waiting.
"""

from __future__ import annotations

import hashlib
import http.server
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape

__all__ = ["Answer", "Clock", "Request", "S3Object", "S3View", "Server", "s3_error"]


@dataclass(frozen=True)
class Request:
    """One request the server received. Header names are lower case."""

    method: str
    target: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def parameter(self, name: str) -> str | None:
        values = self.query.get(name)
        return values[0] if values else None


@dataclass
class Answer:
    """What the server sends for one request."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    omit_length: bool = False
    chunked: bool = False
    break_after: int | None = None
    delay: float = 0.0
    close: bool = False


class _HTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    owner: Server


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        request = Request(
            method=self.command,
            target=self.path,
            path=parsed.path,
            query=parse_qs(parsed.query, keep_blank_values=True),
            headers={name.lower(): value for name, value in self.headers.items()},
        )
        owner: Server = self.server.owner  # type: ignore[attr-defined]
        owner.requests.append(request)
        try:
            answer = owner.respond(request)
        except Exception as exc:  # pragma: no cover - a broken test hook
            answer = Answer(status=500, body=f"respond failed: {exc!r}".encode())
        self._send(answer)

    def _send(self, answer: Answer) -> None:
        try:
            if answer.delay:
                time.sleep(answer.delay)
            headers = dict(answer.headers)
            if answer.chunked:
                headers["Transfer-Encoding"] = "chunked"
            elif not answer.omit_length:
                headers.setdefault("Content-Length", str(len(answer.body)))
            if (answer.omit_length and not answer.chunked) or answer.close:
                headers["Connection"] = "close"
                self.close_connection = True
            self.send_response(answer.status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command == "HEAD":
                return
            payload = answer.body if answer.break_after is None else answer.body[: answer.break_after]
            if answer.chunked:
                if payload:
                    self.wfile.write(f"{len(payload):x}\r\n".encode() + payload + b"\r\n")
                if answer.break_after is None:
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    self.close_connection = True
                self.wfile.flush()
            else:
                self.wfile.write(payload)
                self.wfile.flush()
                if answer.break_after is not None:
                    self.close_connection = True
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True


class Server:
    """A local HTTP server whose replies the test writes, recording each request received."""

    def __init__(self, respond: Callable[[Request], Answer], *, host: str = "127.0.0.1") -> None:
        self.respond = respond
        self.requests: list[Request] = []
        self._httpd = _HTTPServer((host, 0), _Handler)
        self._httpd.owner = self
        self.host = host
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def address(self, target: str = "/") -> str:
        return self.url + target

    def start(self) -> Server:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> Server:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()


def s3_error_xml(code: str, message: str = "") -> bytes:
    """Return the XML body of an S3 error reply."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Error><Code>{escape(code)}</Code><Message>{escape(message)}</Message></Error>"
    ).encode()


def s3_error(status: int, code: str, message: str = "", headers: Mapping[str, str] | None = None) -> Answer:
    """Return an S3 error reply with the given status and error code."""
    out = {"Content-Type": "application/xml"}
    if headers:
        out.update(headers)
    return Answer(status=status, body=s3_error_xml(code, message), headers=out)


@dataclass(frozen=True)
class S3Object:
    """One object in ``S3View``: its bytes and the mark it carries."""

    body: bytes
    mark: str | None = None


def _object_mark(body: bytes) -> str:
    return '"' + hashlib.md5(body).hexdigest() + '"'


class S3View:
    """Answers path-style S3 ``list_objects_v2`` and ``get_object`` requests from a table.

    ``page_size`` splits a listing into pages joined by a continuation token; ``None`` answers
    every listing in one page. Each object's mark is kept as exact text, quotes included, and a
    download whose ``If-Match`` differs gets status 412.
    """

    def __init__(
        self,
        bucket: str,
        objects: Mapping[str, bytes | S3Object],
        *,
        page_size: int | None = None,
    ) -> None:
        self.bucket = bucket
        self.objects: dict[str, S3Object] = {}
        for key, value in objects.items():
            if isinstance(value, S3Object):
                mark = value.mark if value.mark is not None else _object_mark(value.body)
                self.objects[key] = S3Object(value.body, mark)
            else:
                self.objects[key] = S3Object(value, _object_mark(value))
        self.page_size = page_size

    def __call__(self, request: Request) -> Answer:
        if request.path in (f"/{self.bucket}", f"/{self.bucket}/"):
            return self._list(request)
        prefix = f"/{self.bucket}/"
        if request.path.startswith(prefix):
            return self._get(request, unquote(request.path[len(prefix) :]))
        return s3_error(404, "NoSuchBucket", "The specified bucket does not exist")

    def _list(self, request: Request) -> Answer:
        prefix = request.parameter("prefix") or ""
        keys = [key for key in sorted(self.objects) if key.startswith(prefix)]
        start = 0
        token = request.parameter("continuation-token")
        if token is not None:
            try:
                start = int(token)
            except ValueError:
                return s3_error(400, "InvalidArgument", "The continuation token is not valid")
        end = len(keys) if self.page_size is None else min(start + self.page_size, len(keys))
        page = keys[start:end]
        truncated = end < len(keys)
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
            f"<Name>{escape(self.bucket)}</Name>",
            f"<Prefix>{escape(prefix)}</Prefix>",
            f"<KeyCount>{len(page)}</KeyCount>",
            f"<MaxKeys>{self.page_size if self.page_size is not None else 1000}</MaxKeys>",
            f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>",
        ]
        if truncated:
            parts.append(f"<NextContinuationToken>{end}</NextContinuationToken>")
        for key in page:
            item = self.objects[key]
            parts.append(
                "<Contents>"
                f"<Key>{escape(key)}</Key>"
                "<LastModified>2026-01-01T00:00:00.000Z</LastModified>"
                f"<ETag>{escape(item.mark or '')}</ETag>"
                f"<Size>{len(item.body)}</Size>"
                "<StorageClass>STANDARD</StorageClass>"
                "</Contents>"
            )
        parts.append("</ListBucketResult>")
        return Answer(status=200, body="".join(parts).encode(), headers={"Content-Type": "application/xml"})

    def _get(self, request: Request, key: str) -> Answer:
        item = self.objects.get(key)
        if item is None:
            return s3_error(404, "NoSuchKey", "The specified key does not exist")
        if_match = request.header("if-match")
        if if_match is not None and if_match != item.mark:
            return s3_error(412, "PreconditionFailed", "At least one of the pre-conditions did not hold")
        headers = {"Content-Type": "application/octet-stream"}
        if item.mark is not None:
            headers["ETag"] = item.mark
        return Answer(status=200, body=item.body, headers=headers)


class Clock:
    """A clock the test sets: ``sleep`` records each pause and moves the clock forward."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start if start is not None else datetime(2026, 1, 1, tzinfo=UTC)
        self.pauses: list[float] = []
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self.now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.pauses.append(seconds)
            self.now = self.now + timedelta(seconds=seconds)
