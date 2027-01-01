"""List, ask for and fetch files over S3, the web and the local disk against a local server."""

from __future__ import annotations

import gzip
import hashlib
import json
import socket
import ssl
import threading
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest
import urllib3

from hydro_fetch.acquisition.claim import claim_store
from hydro_fetch.acquisition.records import clear_unit
from hydro_fetch.acquisition.transfer import (
    Fetched,
    Lacking,
    Listed,
    LocalSource,
    Refused,
    Repetition,
    S3Source,
    TooLarge,
    TransferError,
    TransferFailed,
    WebSource,
    fetch_files,
)
from hydro_fetch.failures import RetrievalError
from tests.acquisition._server import Answer, Clock, Request, S3View, Server, s3_error


def json_page(reply):
    """An adapter that reads a JSON page of entries and the address of the next page."""
    payload = json.loads(reply.content.decode())
    entries = [
        Listed(entry["name"], entry["address"], entry.get("mark"), entry.get("length")) for entry in payload["entries"]
    ]
    return entries, payload.get("next")


def page_body(entries, next_address=None):
    return json.dumps({"entries": entries, "next": next_address}).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def closed_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


# --- web listing ---------------------------------------------------------------------------


def test_web_listing_reads_both_pages_with_marks():
    def respond(request: Request) -> Answer:
        if request.path == "/list" and request.parameter("page") == "2":
            body = page_body([{"name": "b", "address": server.address("/files/b"), "mark": '"m-b"', "length": 3}])
        elif request.path == "/list":
            body = page_body(
                [{"name": "a", "address": server.address("/files/a"), "mark": '"m-a"', "length": 5}],
                server.address("/list?page=2"),
            )
        else:
            return Answer(status=404)
        return Answer(body=body, headers={"Content-Type": "application/json"})

    server = Server(respond)
    with server:
        entries = list(WebSource().list(server.address("/list"), json_page))
    assert [(entry.name, entry.mark, entry.length) for entry in entries] == [
        ("a", '"m-a"', 5),
        ("b", '"m-b"', 3),
    ]
    assert entries[0].address == server.address("/files/a")
    assert entries[1].address == server.address("/files/b")
    assert [request.target for request in server.requests] == [
        "/list",
        "/list?page=2",
    ]
    assert all(request.header("accept-encoding") == "identity" for request in server.requests)


def test_web_listing_repeats_passing_fault_per_page():
    clock = Clock()

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(status=503, headers={"Retry-After": "2"})
        body = page_body([{"name": "a", "address": server.address("/a"), "mark": None, "length": None}])
        return Answer(body=body)

    server = Server(respond)
    with server:
        entries = list(
            WebSource().list(
                server.address("/list"), json_page, repetition=Repetition(), sleep=clock.sleep, clock=clock
            )
        )
    assert [entry.name for entry in entries] == ["a"]
    assert len(server.requests) == 2
    assert clock.pauses == [2.0]


# --- web fetch -----------------------------------------------------------------------------


def test_web_fetch_writes_the_whole_file_with_its_facts(tmp_path):
    clock = Clock()
    body = b"hello world"

    def respond(request: Request) -> Answer:
        return Answer(body=body, headers={"ETag": '"m-a"'})

    server = Server(respond)
    listed = Listed("a", server.address("/files/a"), '"m-a"', len(body))
    with server:
        fetched = fetch_files(
            WebSource(),
            [listed],
            tmp_path / "out",
            repetition=Repetition(),
            sleep=clock.sleep,
            clock=clock,
        )
    assert len(fetched) == 1
    item = fetched[0]
    assert isinstance(item, Fetched)
    assert (item.name, item.address, item.mark) == ("a", server.address("/files/a"), '"m-a"')
    assert item.length == len(body)
    assert item.sha256 == digest(body)
    assert item.retrieved_at == "2026-01-01T00:00:00Z"
    assert Path(item.path).read_bytes() == body
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["a"]
    request = server.requests[0]
    assert request.header("if-match") == '"m-a"'
    assert request.header("accept-encoding") == "identity"


def test_web_no_mark_listed_sends_no_condition_and_records_null(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"data", headers={"ETag": '"ignored"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), None, None)
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].mark is None
    assert server.requests[0].header("if-match") is None


def test_web_changed_mark_status_412_is_refused_once(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(status=412)

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m-a"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    lacking = caught.value.lacking
    assert [item.name for item in lacking] == ["a"]
    assert "mark" in lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []
    assert list((tmp_path / "out").iterdir()) == []


def test_web_reply_with_another_mark_is_refused_once(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"hello", headers={"ETag": '"m-b"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m-a"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "MarkChanged" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_web_declared_length_other_than_listed_is_a_changed_mark(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"hello", headers={"ETag": '"m-a"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m-a"', 9)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "MarkChanged" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_web_mark_listed_but_reply_carries_none_is_unknown(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"hello")

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m-a"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "UnknownReply" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_web_broken_download_is_repeated_from_the_start(tmp_path):
    clock = Clock()
    body = bytes(range(256)) * 40

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(body=body, headers={"ETag": '"m"'}, break_after=len(body) // 2, close=True)
        return Answer(body=body, headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', len(body))
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].sha256 == digest(body)
    assert fetched[0].length == len(body)
    assert len(server.requests) == 2
    assert all(request.header("range") is None for request in server.requests)
    assert clock.pauses == [1.0]


def test_web_broken_chunked_download_is_repeated_from_the_start(tmp_path):
    clock = Clock()
    body = bytes(range(256)) * 20
    output = tmp_path / "out"
    seen_at_second_request = []

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(body=body, chunked=True, break_after=len(body) // 2, close=True, headers={"ETag": '"m"'})
        seen_at_second_request.extend(path.name for path in output.iterdir())
        return Answer(body=body, chunked=True, headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', len(body))
    with server:
        fetched = fetch_files(WebSource(), [listed], output, repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert fetched[0].sha256 == digest(body)
    assert fetched[0].length == len(body)
    assert len(server.requests) == 2
    assert clock.pauses == [1.0]
    assert seen_at_second_request == []


def test_web_reply_without_a_length_and_not_chunked_is_unknown(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"hello", omit_length=True, headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "UnknownReply" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []
    assert list((tmp_path / "out").iterdir()) == []


def test_web_chunked_reply_is_whole(tmp_path):
    clock = Clock()
    body = b"chunked content"

    def respond(request: Request) -> Answer:
        return Answer(body=body, chunked=True, headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', len(body))
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].length == len(body)
    assert fetched[0].sha256 == digest(body)
    assert len(server.requests) == 1


def test_web_does_not_unpack_what_arrives(tmp_path):
    clock = Clock()
    packed = gzip.compress(b"packed bytes")

    def respond(request: Request) -> Answer:
        return Answer(body=packed, headers={"ETag": '"m"', "Content-Encoding": "gzip"})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', len(packed))
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].length == len(packed)
    assert fetched[0].sha256 == digest(packed)
    assert Path(fetched[0].path).read_bytes() == packed
    assert server.requests[0].header("accept-encoding") == "identity"


# --- pauses --------------------------------------------------------------------------------


def test_web_pause_in_seconds_is_kept_in_full(tmp_path):
    clock = Clock(start=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(status=503, headers={"Retry-After": "7"})
        return Answer(body=b"hello", headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert len(server.requests) == 2
    assert clock.pauses == [7.0]
    assert fetched[0].retrieved_at == "2026-01-01T12:00:07Z"


def test_web_pause_as_a_date_is_kept_in_full(tmp_path):
    start = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    clock = Clock(start=start)
    when = format_datetime(start + timedelta(seconds=30), usegmt=True)

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(status=429, headers={"Retry-After": when})
        return Answer(body=b"hello", headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert len(server.requests) == 2
    assert clock.pauses == [30.0]


def test_pause_is_the_longer_of_backoff_and_retry_after(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(status=503, headers={"Retry-After": "2"})
        return Answer(body=b"hello", headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server:
        fetch_files(
            WebSource(),
            [listed],
            tmp_path / "out",
            repetition=Repetition(pause=5.0),
            sleep=clock.sleep,
            clock=clock,
        )
    assert clock.pauses == [5.0]


def test_pause_doubles_from_the_first_pause_to_the_cap(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(status=503)

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    repetition = Repetition(attempts=4, pause=1.0, max_pause=2.5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=repetition, sleep=clock.sleep, clock=clock)
    assert clock.pauses == [1.0, 2.0, 2.5]
    assert len(server.requests) == 4
    assert "after 4 attempt" in caught.value.lacking[0].reason


def test_pause_longer_than_longest_pause_marks_the_file_lacking(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(status=503, headers={"Retry-After": "7200"})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    repetition = Repetition(longest_pause=3600.0)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=repetition, sleep=clock.sleep, clock=clock)
    reason = caught.value.lacking[0].reason
    assert "7200" in reason
    assert "longest pause" in reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_pause_holds_other_simultaneous_transfers_of_the_call(tmp_path):
    moment_when_a_answered = []
    b_first_waiting_done = threading.Event()
    b_second_started = []

    def respond(request: Request) -> Answer:
        if request.path == "/a":
            if len([r for r in server.requests if r.path == "/a"]) == 1:
                moment_when_a_answered.append(time.monotonic())
                b_first_waiting_done.set()
                return Answer(status=503, headers={"Retry-After": "1"})
            return Answer(body=b"aaa", headers={"ETag": '"ma"'})
        if len([r for r in server.requests if r.path == "/b"]) == 1:
            b_first_waiting_done.wait(timeout=5)
            return Answer(status=500)
        b_second_started.append(time.monotonic())
        return Answer(body=b"bbb", headers={"ETag": '"mb"'})

    server = Server(respond)
    files = [
        Listed("a", server.address("/a"), '"ma"', 3),
        Listed("b", server.address("/b"), '"mb"', 3),
    ]
    repetition = Repetition(pause=0.05, max_pause=0.05)
    with server:
        fetched = fetch_files(
            WebSource(),
            files,
            tmp_path / "out",
            repetition=repetition,
            simultaneous=2,
            sleep=time.sleep,
            clock=lambda: datetime.now(UTC),
        )
    assert sorted(item.name for item in fetched) == ["a", "b"]
    assert b_second_started
    assert b_second_started[0] - moment_when_a_answered[0] >= 0.8


# --- statuses, redirects, transport faults -------------------------------------------------


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_passing_statuses_are_repeated(status, tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return Answer(status=status)
        return Answer(body=b"hello", headers={"ETag": '"m"'})

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].sha256 == digest(b"hello")
    assert len(server.requests) == 2
    assert clock.pauses == [1.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 405, 409, 418])
def test_other_client_statuses_are_refused_once(status, tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(status=status)

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert str(status) in caught.value.lacking[0].reason
    assert "Refused" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


@pytest.mark.parametrize("status", [201, 300, 304, 501, 302])
def test_other_statuses_are_unknown_replies(status, tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(status=status)

    server = Server(respond)
    listed = Listed("a", server.address("/a"), '"m"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "UnknownReply" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_five_redirects_are_followed(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        if request.path == "/r5":
            return Answer(body=b"arrived", headers={"ETag": '"m"'})
        step = int(request.path[2:])
        return Answer(status=302, headers={"Location": f"/r{step + 1}"})

    server = Server(respond)
    listed = Listed("a", server.address("/r0"), '"m"', 7)
    with server:
        fetched = fetch_files(
            WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].sha256 == digest(b"arrived")
    assert [request.path for request in server.requests] == ["/r0", "/r1", "/r2", "/r3", "/r4", "/r5"]


def test_a_sixth_redirect_is_an_unknown_reply(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        if request.path == "/r6":
            return Answer(body=b"too far")
        step = int(request.path[2:])
        return Answer(status=302, headers={"Location": f"/r{step + 1}"})

    server = Server(respond)
    listed = Listed("a", server.address("/r0"), None, None)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "UnknownReply" in caught.value.lacking[0].reason
    assert len(server.requests) == 6
    assert clock.pauses == []


def test_connection_refused_is_a_passing_fault(tmp_path):
    clock = Clock()
    port = closed_port()
    listed = Listed("a", f"http://127.0.0.1:{port}/a", None, None)
    with pytest.raises(TransferFailed) as caught:
        fetch_files(
            WebSource(),
            [listed],
            tmp_path / "out",
            repetition=Repetition(attempts=3),
            sleep=clock.sleep,
            clock=clock,
        )
    assert clock.pauses == [1.0, 2.0]
    assert "passing fault after 3 attempt" in caught.value.lacking[0].reason


def test_timeout_is_a_passing_fault(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"slow", delay=0.3)

    server = Server(respond)
    listed = Listed("a", server.address("/a"), None, None)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(
            WebSource(timeout=0.05),
            [listed],
            tmp_path / "out",
            repetition=Repetition(attempts=2),
            sleep=clock.sleep,
            clock=clock,
        )
    assert clock.pauses == [1.0]
    assert "passing fault" in caught.value.lacking[0].reason


def test_certificate_that_cannot_be_verified_is_refused_once(tmp_path, monkeypatch):
    clock = Clock()

    class Verifying:
        def request(self, *args, **kwargs):
            raise urllib3.exceptions.SSLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))

    source = WebSource()
    monkeypatch.setattr(source, "_pool", Verifying())
    listed = Listed("a", "https://example.invalid/a", None, None)
    with pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "Refused" in caught.value.lacking[0].reason
    assert "certificate" in caught.value.lacking[0].reason
    assert clock.pauses == []


def test_tls_handshake_against_a_plain_server_is_refused_once(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"plain")

    server = Server(respond)
    listed = Listed("a", server.address("/a").replace("http://", "https://"), None, None)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "Refused" in caught.value.lacking[0].reason
    assert clock.pauses == []


# --- failure names every lacking file ------------------------------------------------------


def test_error_names_every_lacking_file_and_asks_for_both(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(status=404)

    server = Server(respond)
    files = [
        Listed("a", server.address("/a"), '"ma"', 1),
        Listed("b", server.address("/b"), '"mb"', 1),
    ]
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), files, tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    lacking = caught.value.lacking
    assert [item.name for item in lacking] == ["a", "b"]
    text = str(caught.value)
    assert "a" in text
    assert "b" in text
    assert server.address("/a") in text
    assert server.address("/b") in text
    assert len(server.requests) == 2
    assert all(isinstance(item, Lacking) for item in lacking)


def test_one_lacking_file_fails_the_whole_call(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        if request.path == "/a":
            return Answer(body=b"whole", headers={"ETag": '"ma"'})
        return Answer(status=404)

    server = Server(respond)
    files = [
        Listed("a", server.address("/a"), '"ma"', 5),
        Listed("b", server.address("/b"), '"mb"', 5),
    ]
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(WebSource(), files, tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert [item.name for item in caught.value.lacking] == ["b"]


# --- S3 ------------------------------------------------------------------------------------


def test_s3_listing_reads_both_pages_with_marks():
    view = S3View("bucket", {"a": b"one", "b": b"two-two", "c": b"3"}, page_size=2)
    server = Server(view)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    with server:
        entries = list(source.list())
    assert [(entry.name, entry.address, entry.length) for entry in entries] == [
        ("a", "s3://bucket/a", 3),
        ("b", "s3://bucket/b", 7),
        ("c", "s3://bucket/c", 1),
    ]
    assert [entry.mark for entry in entries] == [
        '"' + hashlib.md5(b"one").hexdigest() + '"',
        '"' + hashlib.md5(b"two-two").hexdigest() + '"',
        '"' + hashlib.md5(b"3").hexdigest() + '"',
    ]
    assert len(server.requests) == 2
    assert all(request.header("authorization") is None for request in server.requests)
    assert server.requests[0].parameter("list-type") == "2"
    assert server.requests[1].parameter("continuation-token") is not None


def test_s3_fetch_sends_if_match_and_returns_facts(tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})
    server = Server(view)
    mark = view.objects["a"].mark
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", mark, 5)
    with server:
        fetched = fetch_files(
            source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    item = fetched[0]
    assert (item.name, item.address, item.mark) == ("a", "s3://bucket/a", mark)
    assert item.length == 5
    assert item.sha256 == digest(b"hello")
    assert Path(item.path).read_bytes() == b"hello"
    assert server.requests[0].header("if-match") == mark


def test_s3_no_mark_listed_sends_no_condition_and_records_null(tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})
    server = Server(view)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", None, None)
    with server:
        fetched = fetch_files(
            source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].mark is None
    assert server.requests[0].header("if-match") is None


def test_s3_changed_mark_status_412_is_refused_once(tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})
    server = Server(view)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", '"another"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "MarkChanged" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_s3_reply_mark_other_than_listed_is_a_changed_mark(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"hello", headers={"ETag": '"other"'})

    server = Server(respond)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", '"listed"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "MarkChanged" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_s3_declared_length_other_than_listed_is_a_changed_mark(tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})
    server = Server(view)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    mark = view.objects["a"].mark
    listed = Listed("a", "s3://bucket/a", mark, 99)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "MarkChanged" in caught.value.lacking[0].reason
    assert len(server.requests) == 1


@pytest.mark.parametrize("code", ["SlowDown", "RequestTimeout", "InternalError"])
def test_s3_passing_error_codes_are_repeated_whatever_the_status(code, tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})
    mark = view.objects["a"].mark

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return s3_error(400, code)
        return view(request)

    server = Server(respond)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", mark, 5)
    with server:
        fetched = fetch_files(
            source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].sha256 == digest(b"hello")
    assert len(server.requests) == 2
    assert clock.pauses == [1.0]


def test_s3_passing_status_with_retry_after_keeps_the_pause(tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})
    mark = view.objects["a"].mark

    def respond(request: Request) -> Answer:
        if len(server.requests) == 1:
            return s3_error(503, "ServiceUnavailable", headers={"Retry-After": "4"})
        return view(request)

    server = Server(respond)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", mark, 5)
    with server:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert len(server.requests) == 2
    assert clock.pauses == [4.0]


def test_s3_missing_key_is_refused_once(tmp_path):
    clock = Clock()
    view = S3View("bucket", {})
    server = Server(view)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", '"m"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "Refused" in caught.value.lacking[0].reason
    assert "404" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_s3_broken_download_is_repeated_from_the_start(tmp_path):
    clock = Clock()
    body = bytes(range(256)) * 40
    view = S3View("bucket", {"a": body})
    mark = view.objects["a"].mark

    def respond(request: Request) -> Answer:
        answer = view(request)
        if len(server.requests) == 1:
            answer.break_after = len(body) // 2
            answer.close = True
        return answer

    server = Server(respond)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", mark, len(body))
    with server:
        fetched = fetch_files(
            source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock
        )
    assert fetched[0].sha256 == digest(body)
    assert fetched[0].length == len(body)
    assert len(server.requests) == 2
    assert all(request.header("range") is None for request in server.requests)
    assert clock.pauses == [1.0]


def test_s3_reply_without_a_length_is_unknown(tmp_path):
    clock = Clock()
    view = S3View("bucket", {"a": b"hello"})

    def respond(request: Request) -> Answer:
        answer = view(request)
        answer.omit_length = True
        return answer

    server = Server(respond)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    mark = view.objects["a"].mark
    listed = Listed("a", "s3://bucket/a", mark, 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "UnknownReply" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_s3_mark_listed_but_reply_carries_none_is_unknown(tmp_path):
    clock = Clock()

    def respond(request: Request) -> Answer:
        return Answer(body=b"hello")

    server = Server(respond)
    source = S3Source("bucket", region="us-east-1", endpoint_url=server.url)
    listed = Listed("a", "s3://bucket/a", '"m"', 5)
    with server, pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "UnknownReply" in caught.value.lacking[0].reason
    assert len(server.requests) == 1
    assert clock.pauses == []


def test_s3_connection_refused_is_a_passing_fault(tmp_path):
    clock = Clock()
    source = S3Source("bucket", region="us-east-1", endpoint_url=f"http://127.0.0.1:{closed_port()}")
    listed = Listed("a", "s3://bucket/a", None, None)
    with pytest.raises(TransferFailed) as caught:
        fetch_files(
            source,
            [listed],
            tmp_path / "out",
            repetition=Repetition(attempts=2),
            sleep=clock.sleep,
            clock=clock,
        )
    assert clock.pauses == [1.0]
    assert "passing fault after 2 attempt" in caught.value.lacking[0].reason


# --- local ---------------------------------------------------------------------------------


def test_local_list_and_fetch(tmp_path):
    clock = Clock()
    root = tmp_path / "source"
    (root / "sub").mkdir(parents=True)
    (root / "b.txt").write_bytes(b"bee")
    (root / "sub" / "a.txt").write_bytes(b"ay")
    source = LocalSource(root)
    entries = list(source.list())
    assert [entry.name for entry in entries] == ["b.txt", "sub/a.txt"]
    assert [entry.length for entry in entries] == [3, 2]
    assert entries[0].mark == source.mark(root / "b.txt")
    fetched = fetch_files(source, entries, tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert [item.name for item in fetched] == ["b.txt", "sub/a.txt"]
    assert Path(fetched[0].path).read_bytes() == b"bee"
    assert Path(fetched[1].path).read_bytes() == b"ay"
    assert fetched[0].sha256 == digest(b"bee")
    assert fetched[1].sha256 == digest(b"ay")
    assert fetched[0].mark == entries[0].mark
    assert fetched[0].retrieved_at == "2026-01-01T00:00:00Z"


def test_local_file_changed_since_listing_is_a_changed_mark(tmp_path):
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    path = root / "a.txt"
    path.write_bytes(b"first")
    source = LocalSource(root)
    entries = list(source.list())
    path.write_bytes(b"second version")
    with pytest.raises(TransferFailed) as caught:
        fetch_files(source, entries, tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "MarkChanged" in caught.value.lacking[0].reason
    assert clock.pauses == []


def test_local_file_changed_while_copied_is_a_changed_mark(tmp_path, monkeypatch):
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    (root / "a.txt").write_bytes(b"content")
    source = LocalSource(root)
    entries = list(source.list())
    marks = iter([str(entries[0].mark), str(entries[0].mark) + "changed"])
    monkeypatch.setattr(source, "mark", lambda path: next(marks))
    with pytest.raises(TransferFailed) as caught:
        fetch_files(source, entries, tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "changed while it was copied" in caught.value.lacking[0].reason
    assert clock.pauses == []
    assert list((tmp_path / "out").iterdir()) == []


def test_local_prefix_limits_the_listing(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "keep.txt").write_bytes(b"k")
    (root / "skip.txt").write_bytes(b"s")
    entries = list(LocalSource(root).list("keep"))
    assert [entry.name for entry in entries] == ["keep.txt"]


# --- the bytes a call may write ------------------------------------------------------------


def test_transfer_errors_are_retrieval_errors_of_status_two_and_do_not_halt():
    for cls in (TransferError, TransferFailed, TooLarge):
        assert issubclass(cls, RetrievalError)
        assert cls.exit_status == 2
        assert cls.halts is False


def test_most_bytes_counts_every_file_of_one_call(tmp_path):
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    (root / "a.bin").write_bytes(b"a" * 6)
    (root / "b.bin").write_bytes(b"b" * 6)
    source = LocalSource(root)
    entries = list(source.list())
    with pytest.raises(TransferFailed) as caught:
        fetch_files(
            source,
            entries,
            tmp_path / "refused",
            repetition=Repetition(),
            most_bytes=10,
            sleep=clock.sleep,
            clock=clock,
        )
    assert [item.name for item in caught.value.lacking] == ["b.bin"]
    assert "TooLarge" in caught.value.lacking[0].reason
    assert clock.pauses == []
    assert [path.name for path in (tmp_path / "refused").iterdir()] == ["a.bin"]
    fetched = fetch_files(
        source,
        entries,
        tmp_path / "fits",
        repetition=Repetition(),
        most_bytes=12,
        sleep=clock.sleep,
        clock=clock,
    )
    assert [item.name for item in fetched] == ["a.bin", "b.bin"]


def test_most_bytes_removes_the_part_and_gives_its_bytes_back(tmp_path, monkeypatch):
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    (root / "a.bin").write_bytes(b"a" * 100_000)
    (root / "b.bin").write_bytes(b"b" * 70_000)
    source = LocalSource(root)
    calls = []
    real = source._attempt

    def counting(listed, part, **kwargs):
        calls.append(listed.name)
        return real(listed, part, **kwargs)

    monkeypatch.setattr(source, "_attempt", counting)
    entries = list(source.list())
    with pytest.raises(TransferFailed) as caught:
        fetch_files(
            source,
            entries,
            tmp_path / "out",
            repetition=Repetition(),
            most_bytes=70_000,
            sleep=clock.sleep,
            clock=clock,
        )
    assert [item.name for item in caught.value.lacking] == ["a.bin"]
    assert "TooLarge" in caught.value.lacking[0].reason
    assert calls == ["a.bin", "b.bin"]
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["b.bin"]
    assert (tmp_path / "out" / "b.bin").stat().st_size == 70_000


def test_most_bytes_counts_what_stands_in_the_folder_and_clear_unit_empties_it(tmp_path):
    store = tmp_path / "store"
    claim = claim_store(store, "run-1")
    folder = clear_unit(claim, "mrms", "u1", ["a.bin"])
    (folder / "left.bin").write_bytes(b"x" * 6)
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    (root / "a.bin").write_bytes(b"a" * 6)
    source = LocalSource(root)
    entries = list(source.list())
    with pytest.raises(TransferFailed) as caught:
        fetch_files(
            source,
            entries,
            folder,
            repetition=Repetition(),
            most_bytes=10,
            sleep=clock.sleep,
            clock=clock,
        )
    assert "TooLarge" in caught.value.lacking[0].reason
    assert not (folder / "a.bin").exists()
    assert (folder / "left.bin").read_bytes() == b"x" * 6
    folder = clear_unit(claim, "mrms", "u1", ["a.bin"])
    assert list(folder.iterdir()) == []
    fetched = fetch_files(
        source,
        entries,
        folder,
        repetition=Repetition(),
        most_bytes=10,
        sleep=clock.sleep,
        clock=clock,
    )
    assert [item.name for item in fetched] == ["a.bin"]
    assert (folder / "a.bin").read_bytes() == b"a" * 6


# --- large replies and headers alone --------------------------------------------------------


def test_web_large_reply_is_written_without_being_held_in_memory(tmp_path):
    body = b"x" * (16 * 1024 * 1024)
    wanted = digest(body)
    with Server(lambda request: Answer(body=body)) as server:
        listed = Listed("big", server.address("/big"), None, len(body))
        tracemalloc.start()
        try:
            [fetched] = fetch_files(
                WebSource(), [listed], tmp_path, repetition=Repetition(), sleep=time.sleep, clock=Clock()
            )
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

    assert fetched.sha256 == wanted
    assert peak < len(body) // 4


def test_web_head_asks_for_headers_alone_and_raises_for_another_status():
    def respond(request: Request) -> Answer:
        if request.path == "/there":
            return Answer(status=302, headers={"Location": "/here"})
        if request.path == "/here":
            return Answer(headers={"Content-Length": "7", "Last-Modified": "then"}, omit_length=True)
        return Answer(status=404)

    with Server(respond) as server:
        reply = WebSource().head(server.address("/there"))
        with pytest.raises(Refused):
            WebSource().head(server.address("/gone"))

    assert (reply.headers["Content-Length"], reply.content) == ("7", b"")
    assert [request.method for request in server.requests] == ["HEAD", "HEAD", "HEAD"]
