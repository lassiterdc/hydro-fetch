"""Reviewer test: a request for the headers alone leaves its connection usable.

A reply that is still referenced is not closed by garbage collection, so the replies are held here.
Without that the connection is mended by chance and the fault of the pool does not show.
"""

from __future__ import annotations

from hydro_fetch.acquisition.transfer import Repetition, WebSource

from ._server import Answer, Server


def test_headers_alone_can_be_asked_again_while_the_earlier_reply_is_referenced(monkeypatch):
    source = WebSource()
    held = []
    send = source._open

    def holding(*arguments):
        response, address = send(*arguments)
        held.append(response)
        return response, address

    monkeypatch.setattr(source, "_open", holding)
    with Server(lambda request: Answer(body=b"held")) as server:
        statuses = [source.head(server.address("/a"), repetition=Repetition(attempts=1)).status for _ in range(3)]

    assert statuses == [200, 200, 200]
