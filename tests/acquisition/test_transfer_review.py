"""Reviewer cases for the transfer: outcome classes, held pauses, local faults and redirects."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
from datetime import timedelta

import pytest
import urllib3
from botocore.exceptions import SSLError

from hydro_fetch.acquisition.transfer import (
    Listed,
    LocalSource,
    Repetition,
    S3Source,
    TransferFailed,
    WebSource,
    fetch_files,
)
from tests.acquisition._server import Answer, Clock, Request, Server


def test_s3_certificate_that_cannot_be_verified_is_refused_once(tmp_path, monkeypatch):
    clock = Clock()
    source = S3Source("bucket", region="us-east-1")

    def unverified(**arguments):
        raise SSLError(endpoint_url="https://example.invalid", error="certificate verify failed")

    monkeypatch.setattr(source._client, "get_object", unverified)
    listed = Listed("a", "s3://bucket/a", None, None)
    with pytest.raises(TransferFailed) as caught:
        fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert "Refused" in caught.value.lacking[0].reason
    assert clock.pauses == []


def test_connection_closed_during_the_tls_handshake_is_repeated(tmp_path):
    clock = Clock()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def close_each() -> None:
        for _ in range(2):
            connection, _address = listener.accept()
            with connection:
                connection.recv(65536)
                connection.shutdown(socket.SHUT_WR)
                connection.settimeout(1)
                with contextlib.suppress(OSError):
                    connection.recv(65536)

    threading.Thread(target=close_each, daemon=True).start()
    listed = Listed("a", f"https://127.0.0.1:{listener.getsockname()[1]}/a", None, None)
    with listener, pytest.raises(TransferFailed) as caught:
        fetch_files(
            WebSource(timeout=2),
            [listed],
            tmp_path / "out",
            repetition=Repetition(attempts=2),
            sleep=clock.sleep,
            clock=clock,
        )
    assert "passing fault" in caught.value.lacking[0].reason
    assert clock.pauses == [1.0]


@pytest.mark.parametrize(("retry_after", "attempts"), [(30, 1), (7200, 5)])
def test_a_pause_of_a_lacking_file_still_holds_the_other_transfers(retry_after, attempts, tmp_path):
    clock = Clock()
    moment = clock.now + timedelta(seconds=retry_after)
    asked_for_b = []

    def respond(request: Request) -> Answer:
        if request.path == "/a":
            return Answer(status=503, headers={"Retry-After": str(retry_after)})
        asked_for_b.append(clock())
        return Answer(body=b"b")

    with Server(respond) as server, pytest.raises(TransferFailed):
        fetch_files(
            WebSource(),
            [Listed(name, server.address(f"/{name}"), None, None) for name in "ab"],
            tmp_path / "out",
            repetition=Repetition(attempts=attempts),
            sleep=clock.sleep,
            clock=clock,
        )
    assert all(asked >= moment for asked in asked_for_b)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs an unreadable file")
def test_an_unreadable_local_file_is_lacking_and_the_next_one_is_tried(tmp_path):
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    (root / "a").write_bytes(b"a")
    (root / "b").write_bytes(b"b")
    source = LocalSource(root)
    entries = list(source.list())
    (root / "a").chmod(0)
    with pytest.raises(TransferFailed) as caught:
        fetch_files(source, entries, tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert [item.name for item in caught.value.lacking] == ["a"]
    assert (tmp_path / "out" / "b").read_bytes() == b"b"


def test_a_file_that_cannot_be_placed_is_lacking_and_leaves_no_part(tmp_path):
    clock = Clock()
    root = tmp_path / "source"
    root.mkdir()
    (root / "a").write_bytes(b"a")
    source = LocalSource(root)
    out = tmp_path / "out"
    (out / "a").mkdir(parents=True)
    with pytest.raises(TransferFailed) as caught:
        fetch_files(source, list(source.list()), out, repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert [item.name for item in caught.value.lacking] == ["a"]
    assert [path.name for path in out.iterdir()] == ["a"]


def test_a_redirect_to_another_host_does_not_carry_authorization():
    with Server(lambda request: Answer(body=b"ok")) as other:
        location = other.address("/target").replace("127.0.0.1", "localhost")
        with Server(lambda request: Answer(status=302, headers={"Location": location})) as first:
            reply = WebSource().ask(first.address("/"), headers={"Authorization": "Bearer secret"})
        assert reply.content == b"ok"
        assert other.requests[0].header("authorization") is None


@pytest.mark.parametrize("retry_after", ["86400", "1e20"])
def test_a_pause_above_the_longest_pause_is_not_slept_by_the_other_transfers(retry_after, tmp_path):
    clock = Clock()
    asked_for_b = []

    def respond(request: Request) -> Answer:
        if request.path == "/a":
            return Answer(status=503, headers={"Retry-After": retry_after})
        asked_for_b.append(request.path)
        return Answer(body=b"b")

    with Server(respond) as server, pytest.raises(TransferFailed) as caught:
        fetch_files(
            WebSource(),
            [Listed(name, server.address(f"/{name}"), None, None) for name in "ab"],
            tmp_path / "out",
            repetition=Repetition(),
            sleep=clock.sleep,
            clock=clock,
        )
    assert sum(clock.pauses) <= Repetition().longest_pause
    assert asked_for_b == []
    assert [item.name for item in caught.value.lacking] == ["a", "b"]


def test_a_tls_fault_while_the_s3_content_is_read_is_repeated(tmp_path, monkeypatch):
    clock = Clock()
    source = S3Source("bucket", region="us-east-1")
    replies = []

    class Body:
        def __init__(self, broken: bool) -> None:
            self._chunks = [] if broken else [b"hello"]
            self._broken = broken

        def read(self, size: int) -> bytes:
            if self._broken:
                raise urllib3.exceptions.SSLError("decryption failed or bad record mac")
            return self._chunks.pop() if self._chunks else b""

        def close(self) -> None:
            return

    def get_object(**arguments):
        replies.append(arguments["Key"])
        return {"Body": Body(broken=len(replies) == 1), "ContentLength": 5}

    monkeypatch.setattr(source._client, "get_object", get_object)
    listed = Listed("a", "s3://bucket/a", None, None)
    fetched = fetch_files(source, [listed], tmp_path / "out", repetition=Repetition(), sleep=clock.sleep, clock=clock)
    assert fetched[0].length == 5
    assert clock.pauses == [1.0]


def test_a_redirect_to_another_origin_of_the_same_host_does_not_carry_authorization():
    with Server(lambda request: Answer(body=b"ok")) as other:
        location = other.address("/target")
        with Server(lambda request: Answer(status=302, headers={"Location": location})) as first:
            reply = WebSource().ask(first.address("/"), headers={"Authorization": "Bearer secret"})
        assert reply.content == b"ok"
        assert other.requests[0].header("authorization") is None
