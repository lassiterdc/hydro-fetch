"""List, ask for and fetch files from S3, the web and the local disk.

A source has two acts. ``list`` yields :class:`Listed` entries, each with the name and address of
the file, the mark the source gave it and its length when the source stated one. ``fetch_files``
asks the source for one file at a time, writes the bytes to a part file while it works out the
length and the digest, and hands back one :class:`Fetched` for each file.

Every attempt is sorted by the outcome that the source gave. Passing faults are repeated by
``tenacity``; a changed mark, a refused request and an unknown reply are not repeated, and each
file that ends without a whole copy is reported in one :class:`TransferFailed`.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import secrets
import ssl
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Condition, Lock
from typing import TypeVar
from urllib.parse import urljoin, urlsplit

import boto3
import tenacity
import urllib3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    HTTPClientError,
    IncompleteReadError,
)
from botocore.exceptions import ConnectionError as BotoConnectionError
from botocore.exceptions import SSLError as BotoSSLError
from urllib3.util.ssl_ import assert_fingerprint

from hydro_fetch.failures import RetrievalError

_S3_TRANSPORT_ERRORS = (BotoConnectionError, HTTPClientError, IncompleteReadError)
_SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})

__all__ = [
    "Fetched",
    "Lacking",
    "Listed",
    "LocalSource",
    "MarkChanged",
    "Refused",
    "Reply",
    "Repetition",
    "S3Source",
    "StoredSource",
    "TooLarge",
    "TransferError",
    "TransferFailed",
    "UnknownReply",
    "WebSource",
    "fetch_files",
]

_CHUNK = 64 * 1024
_REDIRECTS = (301, 302, 303, 307, 308)
_PASSING_STATUSES = (408, 429, 500, 502, 503, 504)
_PASSING_S3_CODES = ("SlowDown", "RequestTimeout", "InternalError")
_CERT_HAS_EXPIRED = 10  # OpenSSL X509_V_ERR_CERT_HAS_EXPIRED
_NO_CHECK_TIME = 0x200000  # OpenSSL X509_V_FLAG_NO_CHECK_TIME, which `ssl` does not name

T = TypeVar("T")


@dataclass(frozen=True)
class Repetition:
    """How often and how long a passing fault is repeated.

    ``attempts`` counts every attempt, the first one included. The pause before attempt ``n + 1``
    is ``min(pause * 2 ** (n - 1), max_pause)``. A pause the source asks for that is longer than
    ``longest_pause`` is never shortened; the file then counts as lacking.
    """

    attempts: int = 5
    pause: float = 1.0
    max_pause: float = 60.0
    longest_pause: float = 3600.0


_DEFAULT_REPETITION = Repetition()


@dataclass(frozen=True)
class Listed:
    """One file a source lists: its name at the source, where to ask for it, its mark and length."""

    name: str
    address: str
    mark: str | None
    length: int | None


@dataclass(frozen=True)
class Fetched:
    """One file whose whole content was received and written to ``path``."""

    name: str
    address: str
    mark: str | None
    path: str
    length: int
    sha256: str
    retrieved_at: str


@dataclass(frozen=True)
class Lacking:
    """One file that no whole copy could be fetched for, and why; ``error`` names the class of the failure."""

    name: str
    address: str
    reason: str
    error: str


@dataclass(frozen=True)
class Reply:
    """What the web answered: the status, the headers and the content exactly as it arrived."""

    status: int
    headers: Mapping[str, str]
    content: bytes


class TransferError(RetrievalError):
    """The base of every outcome that ends an attempt without a whole copy."""


class MarkChanged(TransferError):  # noqa: N818
    """The source no longer holds the file with the mark, or the length, that was listed."""


class Refused(TransferError):  # noqa: N818
    """The source refused the request, and another attempt will not change that."""


class UnknownReply(TransferError):  # noqa: N818
    """The reply is not one the transfer can read as a whole file."""


class _PassingFault(TransferError):  # noqa: N818
    """A failure that may be gone at the next attempt, with the pause the source asked for."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


class TooLarge(TransferError):  # noqa: N818
    """The files of one call would take more bytes on disk than it was given."""


class _PartWriteError(TransferError):
    """The part file of one attempt could not be written to the local disk."""


class TransferFailed(TransferError):  # noqa: N818
    """At least one file of a ``fetch_files`` call ended without a whole copy."""

    def __init__(self, lacking: Sequence[Lacking]) -> None:
        self.lacking = list(lacking)
        parts = [f"{item.name} at {item.address}: {item.reason}" for item in self.lacking]
        super().__init__(f"{len(self.lacking)} file(s) lacking: " + "; ".join(parts))


@dataclass(frozen=True)
class _Attempt:
    """The facts one whole attempt established about the received bytes."""

    mark: str | None
    length: int
    sha256: str
    retrieved_at: str


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _plus(moment: datetime, seconds: float) -> datetime:
    return moment + timedelta(seconds=seconds)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _origin(address: str) -> tuple[str, str, int | None]:
    """The scheme, host and effective port of an address, so a redirect to another origin is seen."""
    parts = urlsplit(address)
    scheme = parts.scheme.lower()
    default = 443 if scheme == "https" else 80 if scheme == "http" else None
    try:
        port = parts.port
    except ValueError:
        port = None
    return (scheme, (parts.hostname or "").lower(), port if port is not None else default)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _parse_retry_after(value: str | None, clock: Callable[[], datetime]) -> float | None:
    """Read a ``Retry-After`` as seconds, or as a date turned into seconds from ``clock``."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - clock()).total_seconds())


class _Room:
    """The bytes one call may still write, counted over all its files, unfinished ones included.

    What stands in the directory already takes its share, so a call after an interrupted one cannot
    bring the directory above ``most_bytes``.
    """

    def __init__(self, most_bytes: int | None, directory: Path) -> None:
        self._left = most_bytes
        if most_bytes is not None:
            there = sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())
            self._left = max(0, most_bytes - there)
        self._taken: dict[Path, int] = {}
        self._lock = Lock()

    def take(self, part: Path, count: int) -> None:
        with self._lock:
            if self._left is None:
                return
            if count > self._left:
                raise TooLarge(f"the next {count} bytes would pass the size stated for these files")
            self._left -= count
            self._taken[part] = self._taken.get(part, 0) + count

    def give_back(self, part: Path) -> None:
        with self._lock:
            if self._left is not None:
                self._left += self._taken.pop(part, 0)


class _PauseGate:
    """A moment no transfer of one call starts a request before, or a pause no transfer may wait out."""

    def __init__(self, sleep: Callable[[float], None], clock: Callable[[], datetime]) -> None:
        self._condition = Condition()
        self._until: datetime | None = None
        self._blocked: str | None = None
        self._sleeping = False
        self._sleep = sleep
        self._clock = clock

    def hold(self, until: datetime) -> None:
        with self._condition:
            if self._until is None or until > self._until:
                self._until = until
                self._condition.notify_all()

    def block(self, reason: str) -> None:
        with self._condition:
            if self._blocked is None:
                self._blocked = reason
                self._condition.notify_all()

    def wait(self) -> None:
        while True:
            with self._condition:
                if self._blocked is not None:
                    raise Refused(f"not requested: {self._blocked}")
                until = self._until
                if until is None or self._clock() >= until:
                    return
                if self._sleeping:
                    self._condition.wait()
                    continue
                self._sleeping = True
                remaining = (until - self._clock()).total_seconds()
            try:
                self._sleep(remaining)
            finally:
                with self._condition:
                    self._sleeping = False
                    self._condition.notify_all()


def _retry_wait(repetition: Repetition) -> Callable[[tenacity.RetryCallState], float]:
    def wait(state: tenacity.RetryCallState) -> float:
        fault = state.outcome.exception() if state.outcome is not None else None
        backoff = min(repetition.pause * (2 ** (state.attempt_number - 1)), repetition.max_pause)
        asked = fault.retry_after if isinstance(fault, _PassingFault) and fault.retry_after is not None else 0.0
        return max(backoff, asked)

    return wait


def _run(
    action: Callable[[], T],
    repetition: Repetition,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
    gate: _PauseGate,
) -> T:
    """Run ``action`` and repeat only a passing fault, holding the shared pause gate."""

    def guarded() -> T:
        try:
            return action()
        except _PassingFault as fault:
            if fault.retry_after:
                if fault.retry_after > repetition.longest_pause:
                    gate.block(
                        f"the source asked to wait {fault.retry_after:g} s before the next attempt, "
                        f"longer than the {repetition.longest_pause:g} s longest pause: {fault}"
                    )
                else:
                    gate.hold(_plus(clock(), fault.retry_after))
            raise

    def should_retry(state: tenacity.RetryCallState) -> bool:
        if state.outcome is None or not state.outcome.failed:
            return False
        fault = state.outcome.exception()
        if not isinstance(fault, _PassingFault):
            return False
        return not (fault.retry_after is not None and fault.retry_after > repetition.longest_pause)

    retrying = tenacity.Retrying(
        sleep=sleep,
        stop=tenacity.stop_after_attempt(repetition.attempts),
        wait=_retry_wait(repetition),
        retry=should_retry,
        reraise=True,
    )
    return retrying(guarded)


def _check_status(status: int, retry_after: str | None, clock: Callable[[], datetime], where: str) -> None:
    """Raise the outcome for a reply status; return only for status 200."""
    if status == 200:
        return
    if status in _PASSING_STATUSES:
        raise _PassingFault(f"{where}: status {status}", _parse_retry_after(retry_after, clock))
    if status == 412:
        raise MarkChanged(f"{where}: the mark changed (status 412)")
    if 400 <= status <= 499:
        raise Refused(f"{where}: refused with status {status}")
    raise UnknownReply(f"{where}: unknown status {status}")


def _classify_client_error(exc: ClientError, clock: Callable[[], datetime], where: str) -> TransferError:
    response = exc.response or {}
    error = response.get("Error", {})
    code = str(error.get("Code", ""))
    metadata = response.get("ResponseMetadata", {})
    status = int(metadata.get("HTTPStatusCode", 0))
    headers = metadata.get("HTTPHeaders", {})
    pause = _parse_retry_after(_header(headers, "Retry-After"), clock)
    if code in _PASSING_S3_CODES:
        return _PassingFault(f"{where}: S3 error {code}", pause)
    if status in _PASSING_STATUSES:
        return _PassingFault(f"{where}: status {status} ({code or 'error'})", pause)
    if status == 412:
        return MarkChanged(f"{where}: the mark changed (status 412)")
    if 400 <= status <= 499:
        return Refused(f"{where}: refused with status {status} ({code or 'error'})")
    return UnknownReply(f"{where}: unknown S3 reply {code or 'without code'} with status {status}")


def _causes(exc: BaseException) -> Iterator[BaseException]:
    """Yield a fault and every fault it wraps or follows, each once."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        reason = getattr(current, "reason", None)
        if isinstance(reason, BaseException):
            stack.append(reason)
        for arg in getattr(current, "args", ()):
            if isinstance(arg, BaseException):
                stack.append(arg)
        cause = current.__cause__ or current.__context__
        if cause is not None:
            stack.append(cause)


def _certificate_failure(exc: BaseException) -> bool:
    if any(isinstance(fault, ssl.SSLCertVerificationError) for fault in _causes(exc)):
        return True
    text = str(exc).lower()
    return "certificate_verify_failed" in text or "certificate verify failed" in text


def _expired_certificate(exc: BaseException) -> bool:
    """Whether verification failed because a certificate is past its date, and for no earlier reason."""
    return any(
        isinstance(fault, ssl.SSLCertVerificationError) and getattr(fault, "verify_code", None) == _CERT_HAS_EXPIRED
        for fault in _causes(exc)
    )


def _connection_lost_in_handshake(exc: BaseException) -> bool:
    """Whether the fault chain says the peer closed the connection during the TLS handshake."""
    lost = ssl.SSLEOFError | ssl.SSLZeroReturnError | ConnectionResetError | BrokenPipeError
    return any(isinstance(fault, lost) for fault in _causes(exc))


def _ssl_failure(exc: BaseException, where: str) -> TransferError:
    """Sort a TLS failure: an unverifiable certificate is refused, a closed handshake is a passing fault."""
    if _certificate_failure(exc):
        return Refused(f"{where}: certificate cannot be verified: {exc}")
    if _connection_lost_in_handshake(exc):
        return _PassingFault(f"{where}: connection lost during the TLS handshake: {exc}")
    return Refused(f"{where}: TLS handshake refused: {exc}")


def _write_part(part: Path, chunks: Iterable[bytes], room: _Room) -> tuple[int, str]:
    """Write ``chunks`` to ``part``, flush it to disk, and return its length and SHA-256.

    An error from reading ``chunks`` propagates unchanged, so the source classifies it; an error of the
    part file itself is a :class:`_PartWriteError`, which no source repeats.
    """
    digest = hashlib.sha256()
    length = 0
    iterator = iter(chunks)
    reading = False
    try:
        with open(part, "wb") as handle:
            while True:
                reading = True
                try:
                    chunk = next(iterator)
                except StopIteration:
                    reading = False
                    break
                reading = False
                if not chunk:
                    continue
                room.take(part, len(chunk))
                handle.write(chunk)
                digest.update(chunk)
                length += len(chunk)
            reading = False
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        if reading:
            raise
        raise _PartWriteError(f"cannot write the part file {part}: {exc}") from exc
    return length, digest.hexdigest()


def _remove(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


class S3Source:
    """An S3 bucket, listed and fetched with unsigned requests over path-style addresses."""

    def __init__(self, bucket: str, *, region: str, endpoint_url: str | None = None) -> None:
        self.bucket = bucket
        self.region = region
        self.endpoint_url = endpoint_url
        options: dict[str, object] = {
            "signature_version": UNSIGNED,
            "retries": {"total_max_attempts": 1},
        }
        if endpoint_url is not None:
            options["s3"] = {"addressing_style": "path"}
        self._client = boto3.session.Session(region_name=region).client(
            "s3",
            endpoint_url=endpoint_url,
            config=Config(**options),
        )

    def address(self, key: str) -> str:
        """The `s3://` address of the object `key` in the bucket."""
        return f"s3://{self.bucket}/{key}"

    def list(
        self,
        prefix: str = "",
        *,
        repetition: Repetition = _DEFAULT_REPETITION,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = _utcnow,
    ) -> Iterator[Listed]:
        """Yield every object under ``prefix``, one repeatable request for each page."""
        gate = _PauseGate(sleep, clock)
        token: str | None = None
        while True:
            current = token

            def page(current_token: str | None = current) -> dict[str, object]:
                gate.wait()
                arguments: dict[str, object] = {"Bucket": self.bucket, "Prefix": prefix}
                if current_token is not None:
                    arguments["ContinuationToken"] = current_token
                try:
                    return self._client.list_objects_v2(**arguments)
                except ClientError as exc:
                    raise _classify_client_error(exc, clock, self.address(prefix)) from exc
                except BotoSSLError as exc:
                    raise _ssl_failure(exc, self.address(prefix)) from exc
                except _S3_TRANSPORT_ERRORS as exc:
                    raise _PassingFault(f"{self.address(prefix)}: {type(exc).__name__}: {exc}") from exc

            reply = _run(page, repetition, sleep, clock, gate)
            for item in reply.get("Contents", ()):  # type: ignore[union-attr]
                key = str(item["Key"])
                yield Listed(
                    name=key,
                    address=self.address(key),
                    mark=item.get("ETag"),
                    length=item.get("Size"),
                )
            if not reply.get("IsTruncated"):
                return
            token = reply.get("NextContinuationToken")  # type: ignore[assignment]
            if not token:
                raise UnknownReply(f"{self.address(prefix)}: the listing is truncated without a continuation token")

    def _attempt(
        self,
        listed: Listed,
        part: Path,
        *,
        gate: _PauseGate,
        clock: Callable[[], datetime],
        room: _Room,
    ) -> _Attempt:
        arguments: dict[str, object] = {"Bucket": self.bucket, "Key": listed.name}
        if listed.mark is not None:
            arguments["IfMatch"] = listed.mark
        gate.wait()
        try:
            reply = self._client.get_object(**arguments)
        except ClientError as exc:
            raise _classify_client_error(exc, clock, listed.address) from exc
        except BotoSSLError as exc:
            raise _ssl_failure(exc, listed.address) from exc
        except _S3_TRANSPORT_ERRORS as exc:
            raise _PassingFault(f"{listed.address}: {type(exc).__name__}: {exc}") from exc
        metadata = reply.get("ResponseMetadata", {})
        headers = metadata.get("HTTPHeaders", {})
        etag = reply.get("ETag")
        if listed.mark is not None:
            if etag is None:
                raise UnknownReply(f"{listed.address}: the reply carries no mark though {listed.mark!r} was listed")
            if etag != listed.mark:
                raise MarkChanged(f"{listed.address}: the reply mark {etag!r} differs from the listed {listed.mark!r}")
        declared = reply.get("ContentLength")
        chunked = "chunked" in (_header(headers, "Transfer-Encoding") or "").lower()
        if declared is None and not chunked:
            raise UnknownReply(f"{listed.address}: the reply states no length and is not chunked")
        if declared is not None and listed.length is not None and declared != listed.length:
            raise MarkChanged(
                f"{listed.address}: the declared length {declared} differs from the listed {listed.length}"
            )
        body = reply["Body"]
        try:
            length, digest = _write_part(part, iter(lambda: body.read(_CHUNK), b""), room)
        except (*_S3_TRANSPORT_ERRORS, urllib3.exceptions.SSLError, OSError) as exc:
            raise _PassingFault(f"{listed.address}: content broke off: {exc}") from exc
        finally:
            body.close()
        if declared is not None and length != declared:
            raise _PassingFault(f"{listed.address}: received {length} of {declared} declared bytes")
        return _Attempt(listed.mark, length, digest, _stamp(clock()))


def _pinned_pool(sha256: str, timeout: urllib3.Timeout) -> urllib3.PoolManager:
    """A pool that ignores certificate dates and talks only to the leaf certificate of ``sha256``.

    The chain and the host name are verified as usual. The fingerprint is compared after the
    handshake and before a request is sent.
    """
    # The context urllib3 makes for itself, so that only the check of the dates differs.
    context = urllib3.util.create_urllib3_context()
    context.load_default_certs()
    context.verify_flags |= _NO_CHECK_TIME

    class PinnedConnection(urllib3.connection.HTTPSConnection):
        def connect(self) -> None:
            super().connect()
            # Not the ``assert_fingerprint`` option of urllib3, which switches the host name check off.
            try:
                assert_fingerprint(self.sock.getpeercert(binary_form=True), sha256)
            except urllib3.exceptions.SSLError:
                self.close()
                raise

    class PinnedPool(urllib3.HTTPSConnectionPool):
        ConnectionCls = PinnedConnection

    pool = urllib3.PoolManager(retries=False, cert_reqs="CERT_REQUIRED", ssl_context=context, timeout=timeout)
    pool.pool_classes_by_scheme = {**pool.pool_classes_by_scheme, "https": PinnedPool}
    return pool


class WebSource:
    """The web, through ``urllib3`` with parts, redirects and certificates in its care.

    ``ask(address)`` returns the status, headers and unchanged content of any reply. ``list``,
    ``head`` and ``fetch`` decide what a reply means. A fetch writes the content as it arrives.

    ``mark_header`` names the header of a reply that carries the mark of a file, and ``mark_form``
    brings its value to the form of the listed mark. Only an ``ETag`` is also sent as a condition.

    ``expired_certificate`` names one host and the SHA-256 of one leaf certificate. When that host
    fails verification because the certificate has expired, the request is sent again to exactly
    that certificate. Every other failure, host and certificate is refused.
    """

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        mark_header: str = "ETag",
        mark_form: Callable[[str], str] | None = None,
        expired_certificate: tuple[str, str] | None = None,
    ) -> None:
        self.timeout = timeout
        self.mark_header = mark_header
        self.mark_form = mark_form
        self._pool = urllib3.PoolManager(
            retries=False,
            cert_reqs="CERT_REQUIRED",
            timeout=urllib3.Timeout(connect=timeout, read=timeout),
        )
        self._pinned: tuple[str, urllib3.PoolManager] | None = None
        if expired_certificate is not None:
            host, sha256 = expired_certificate
            self._pinned = (host.lower(), _pinned_pool(sha256, urllib3.Timeout(connect=timeout, read=timeout)))

    def _request(self, method: str, address: str, headers: Mapping[str, str]) -> urllib3.BaseHTTPResponse:
        """Send one request, and send it again to the pinned certificate when that host's has expired."""

        def send(pool: urllib3.PoolManager) -> urllib3.BaseHTTPResponse:
            return pool.request(
                method,
                address,
                headers=headers,
                redirect=False,
                preload_content=False,
                timeout=urllib3.Timeout(connect=self.timeout, read=self.timeout),
            )

        try:
            return send(self._pool)
        except urllib3.exceptions.SSLError as exc:
            if self._pinned is None or urlsplit(address).hostname != self._pinned[0] or not _expired_certificate(exc):
                raise
        # Outside the handler, so a fault of this attempt does not carry the expiry as its context.
        return send(self._pinned[1])

    def _open(
        self, method: str, address: str, headers: Mapping[str, str] | None = None
    ) -> tuple[urllib3.BaseHTTPResponse, str]:
        """Send a request, follow five redirects, and return the unread response and its address."""
        request_headers = {"Accept-Encoding": "identity"}
        if headers:
            request_headers.update(headers)
        current = address
        followed = 0
        while True:
            try:
                response = self._request(method, current, request_headers)
            except urllib3.exceptions.SSLError as exc:
                raise _ssl_failure(exc, current) from exc
            except (urllib3.exceptions.HTTPError, OSError) as exc:
                raise _PassingFault(f"{current}: {type(exc).__name__}: {exc}") from exc
            location = _header(response.headers, "Location") if response.status in _REDIRECTS else None
            if location is None or followed >= 5:
                return response, current
            response.drain_conn()
            response.release_conn()
            followed += 1
            target = urljoin(current, location)
            if _origin(target) != _origin(current):
                request_headers = {
                    name: value for name, value in request_headers.items() if name.lower() not in _SENSITIVE_HEADERS
                }
            current = target

    def ask(self, address: str, headers: Mapping[str, str] | None = None) -> Reply:
        """Return the status, headers and unchanged content of any reply, following five redirects."""
        response, current = self._open("GET", address, headers)
        try:
            content = response.read(decode_content=False)
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            raise _PassingFault(f"{current}: content broke off: {exc}") from exc
        finally:
            response.release_conn()
        return Reply(response.status, response.headers, content)

    def head(
        self,
        address: str,
        *,
        repetition: Repetition = _DEFAULT_REPETITION,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = _utcnow,
    ) -> Reply:
        """Ask for the headers alone; return the reply of status 200 and raise for any other."""
        gate = _PauseGate(sleep, clock)

        def once() -> Reply:
            gate.wait()
            response, _ = self._open("HEAD", address)
            # Closes the bodiless reply; without it the connection goes back to the pool unusable.
            response.drain_conn()
            response.release_conn()
            _check_status(response.status, _header(response.headers, "Retry-After"), clock, address)
            return Reply(response.status, response.headers, b"")

        return _run(once, repetition, sleep, clock, gate)

    def list(
        self,
        address: str,
        read_page: Callable[[Reply], tuple[Iterable[Listed], str | None]],
        *,
        repetition: Repetition = _DEFAULT_REPETITION,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = _utcnow,
    ) -> Iterator[Listed]:
        """Yield the entries of every page, calling ``read_page(reply)`` for each one.

        ``read_page`` returns the entries of one page and the address of the next page, or ``None``.
        """
        gate = _PauseGate(sleep, clock)
        current: str | None = address
        while current is not None:

            def page(where: str = current) -> Reply:
                gate.wait()
                reply = self.ask(where)
                _check_status(reply.status, _header(reply.headers, "Retry-After"), clock, where)
                return reply

            reply = _run(page, repetition, sleep, clock, gate)
            entries, current = read_page(reply)
            yield from entries

    def _attempt(
        self,
        listed: Listed,
        part: Path,
        *,
        gate: _PauseGate,
        clock: Callable[[], datetime],
        room: _Room,
    ) -> _Attempt:
        conditional = listed.mark is not None and self.mark_header.lower() == "etag"
        gate.wait()
        response, _ = self._open("GET", listed.address, {"If-Match": listed.mark} if conditional else None)
        whole = False
        try:
            _check_status(response.status, _header(response.headers, "Retry-After"), clock, listed.address)
            declared = self._declared_length(listed, response.headers)
            try:
                length, digest = _write_part(part, response.stream(_CHUNK, decode_content=False), room)
            except (urllib3.exceptions.HTTPError, OSError) as exc:
                raise _PassingFault(f"{listed.address}: content broke off: {exc}") from exc
            if declared is not None and length != declared:
                raise _PassingFault(f"{listed.address}: received {length} of {declared} declared bytes")
            whole = True
        finally:
            # A connection with unread content cannot be used again.
            if not whole:
                response.close()
            response.release_conn()
        return _Attempt(listed.mark, length, digest, _stamp(clock()))

    def _declared_length(self, listed: Listed, headers: Mapping[str, str]) -> int | None:
        """Check the headers of a reply against what was listed; return the length it declares."""
        if listed.mark is not None:
            mark = _header(headers, self.mark_header)
            if mark is None:
                raise UnknownReply(f"{listed.address}: the reply carries no mark though {listed.mark!r} was listed")
            if self.mark_form is not None:
                try:
                    mark = self.mark_form(mark)
                except (TypeError, ValueError) as exc:
                    raise UnknownReply(f"{listed.address}: the mark {mark!r} cannot be read") from exc
            if mark != listed.mark:
                raise MarkChanged(f"{listed.address}: the reply mark {mark!r} differs from the listed {listed.mark!r}")
        declared_text = _header(headers, "Content-Length")
        try:
            declared = int(declared_text) if declared_text is not None else None
        except ValueError as exc:
            raise UnknownReply(f"{listed.address}: the declared length {declared_text!r} is not a number") from exc
        chunked = "chunked" in (_header(headers, "Transfer-Encoding") or "").lower()
        if declared is None and not chunked:
            raise UnknownReply(f"{listed.address}: the reply states no length and is not chunked")
        if declared is not None and listed.length is not None and declared != listed.length:
            raise MarkChanged(
                f"{listed.address}: the declared length {declared} differs from the listed {listed.length}"
            )
        return declared


class LocalSource:
    """Files on the local disk under ``root``, marked by modification time and size."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def mark(self, path: str | Path) -> str:
        """The mark of one local file, made from its modification time and size."""
        stat = Path(path).stat()
        return f"{stat.st_mtime_ns}:{stat.st_size}"

    def list(
        self,
        prefix: str = "",
        *,
        repetition: Repetition = _DEFAULT_REPETITION,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = _utcnow,
    ) -> Iterator[Listed]:
        """Yield every file of the tree, in name order, with its mark and length."""
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            name = path.relative_to(self.root).as_posix()
            if not name.startswith(prefix):
                continue
            try:
                mark = self.mark(path)
            except FileNotFoundError:
                continue
            yield Listed(name=name, address=str(path), mark=mark, length=int(mark.rsplit(":", 1)[1]))

    def _attempt(
        self,
        listed: Listed,
        part: Path,
        *,
        gate: _PauseGate,
        clock: Callable[[], datetime],
        room: _Room,
    ) -> _Attempt:
        path = Path(listed.address)
        try:
            before = self.mark(path)
        except FileNotFoundError as exc:
            raise Refused(f"{listed.address}: the file is gone") from exc
        except OSError as exc:
            raise Refused(f"{listed.address}: cannot read the file: {exc}") from exc
        if listed.mark is not None and before != listed.mark:
            raise MarkChanged(f"{listed.address}: the mark {before} differs from the listed {listed.mark}")
        listed_size = int(before.rsplit(":", 1)[1])
        if listed.length is not None and listed.length != listed_size:
            raise MarkChanged(f"{listed.address}: the length {listed_size} differs from the listed {listed.length}")
        try:
            with open(path, "rb") as source_file:
                length, digest = _write_part(part, iter(lambda: source_file.read(_CHUNK), b""), room)
        except FileNotFoundError as exc:
            raise Refused(f"{listed.address}: the file is gone") from exc
        except OSError as exc:
            raise Refused(f"{listed.address}: cannot read the file: {exc}") from exc
        try:
            after = self.mark(path)
        except FileNotFoundError as exc:
            raise MarkChanged(f"{listed.address}: the file changed while it was copied") from exc
        except OSError as exc:
            raise Refused(f"{listed.address}: cannot read the file: {exc}") from exc
        if after != before:
            raise MarkChanged(f"{listed.address}: the file changed while it was copied")
        return _Attempt(listed.mark, length, digest, _stamp(clock()))


class StoredSource(LocalSource):
    """Stored files that stand in for a source, each under its name there and marked by its content."""

    def mark(self, path: str | Path) -> str:
        """The mark of one stored file: its SHA-256 and size, the same in every checkout."""
        with open(path, "rb") as stored:
            digest = hashlib.file_digest(stored, "sha256")
            return f"{digest.hexdigest()}:{stored.tell()}"

    def _attempt(
        self,
        listed: Listed,
        part: Path,
        *,
        gate: _PauseGate,
        clock: Callable[[], datetime],
        room: _Room,
    ) -> _Attempt:
        path = self.root / listed.name
        if listed.address != str(path) or not path.is_file():
            raise Refused(f"{listed.address}: not stored")
        return super()._attempt(listed, part, gate=gate, clock=clock, room=room)


def _lacking_reason(exc: TransferError, repetition: Repetition) -> str:
    if isinstance(exc, _PassingFault):
        if exc.retry_after is not None and exc.retry_after > repetition.longest_pause:
            return (
                f"the source asked to wait {exc.retry_after:g} s before the next attempt, "
                f"longer than the {repetition.longest_pause:g} s longest pause: {exc}"
            )
        return f"passing fault after {repetition.attempts} attempt(s): {exc}"
    return f"{type(exc).__name__}: {exc}"


def _final_path(directory: Path, name: str) -> Path:
    final = directory / name
    root = directory.resolve()
    if not final.resolve().is_relative_to(root):
        raise Refused(f"the name {name!r} leaves the directory {directory}")
    return final


def _fetch_one(
    source: S3Source | WebSource | LocalSource,
    listed: Listed,
    directory: Path,
    repetition: Repetition,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
    gate: _PauseGate,
    room: _Room,
) -> Fetched | Lacking:
    part = directory / f"{secrets.token_hex(8)}.part"

    def attempt_once() -> _Attempt:
        try:
            return source._attempt(listed, part, gate=gate, clock=clock, room=room)
        except TransferError:
            _remove(part)
            room.give_back(part)
            raise

    try:
        final = _final_path(directory, listed.name)
        attempt = _run(attempt_once, repetition, sleep, clock, gate)
    except TransferError as exc:
        _remove(part)
        return Lacking(listed.name, listed.address, _lacking_reason(exc, repetition), type(exc).__name__)
    except BaseException:
        _remove(part)
        raise
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part, final)
    except OSError as exc:
        _remove(part)
        room.give_back(part)
        return Lacking(listed.name, listed.address, f"cannot place the file at {final}: {exc}", type(exc).__name__)
    return Fetched(
        name=listed.name,
        address=listed.address,
        mark=attempt.mark,
        path=str(final),
        length=attempt.length,
        sha256=attempt.sha256,
        retrieved_at=attempt.retrieved_at,
    )


def fetch_files(
    source: S3Source | WebSource | LocalSource,
    files: Iterable[Listed],
    directory: str | Path,
    *,
    repetition: Repetition,
    simultaneous: int = 1,
    most_bytes: int | None = None,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> list[Fetched]:
    """Fetch every listed file into ``directory`` and return one :class:`Fetched` for each.

    Every file is tried, also after another has failed. When any file lacks a whole copy, nothing
    is returned and one :class:`TransferFailed` names every lacking file. With ``most_bytes`` the
    call writes no more than that many bytes in all, what stands in ``directory`` already counted
    and unfinished files included; a file that would pass it ends as lacking with :class:`TooLarge`.
    """
    items = list(files)
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    gate = _PauseGate(sleep, clock)
    room = _Room(most_bytes, target)

    def work(item: Listed) -> Fetched | Lacking:
        return _fetch_one(source, item, target, repetition, sleep, clock, gate, room)

    if simultaneous > 1:
        with ThreadPoolExecutor(max_workers=simultaneous) as executor:
            results = list(executor.map(work, items))
    else:
        results = [work(item) for item in items]
    lacking = [result for result in results if isinstance(result, Lacking)]
    if lacking:
        raise TransferFailed(lacking)
    return [result for result in results if isinstance(result, Fetched)]
