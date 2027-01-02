"""Review: the switch stands in for every supported source, also those the stored folder has no file of."""

from __future__ import annotations

import socket
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hydro_fetch.acquisition import source
from hydro_fetch.acquisition.source import Asked, adapter_for

STORED = Path(__file__).resolve().parents[2] / "scripts" / "docs" / "stored"


@pytest.mark.parametrize(
    "dataset", ["aorc", "tide_gage_level_6min", "tide_gage_level_1hr", "tide_gage_prediction_6min"]
)
def test_a_source_without_stored_files_holds_nothing_and_asks_no_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dataset: str
):
    def refuse(*args, **kwargs):
        raise AssertionError("the network was asked")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(source, "stored_files", STORED)
    replies = tmp_path / "runs" / "one" / "replies"
    replies.mkdir(parents=True)
    gage = dataset.startswith("tide")
    asked = Asked(
        (date(2023, 10, 10),),
        "8638610" if gage else None,
        "MLLW" if gage else None,
        None,
        {},
        replies,
        None,
        lambda: datetime.now(UTC),
    )

    answer = adapter_for(dataset).look_up(asked)

    assert (answer.holds, answer.files, answer.withdrawn) == (frozenset(), (), ())
    # A gage asks by address, which is refused; AORC lists a prefix that holds nothing.
    assert all("not stored" in reason for _, reason in answer.failed)
    assert bool(answer.failed) is gage
    assert not [path for path in replies.rglob("*") if path.is_file()]
