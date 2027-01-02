"""Stored files in the place of every source: look-up, retrieval, what is absent, and the record."""

from __future__ import annotations

import socket
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hydro_fetch.acquisition import source
from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import Asked, FoundFile, adapter_for
from hydro_fetch.acquisition.transfer import (
    Listed,
    LocalSource,
    Repetition,
    StoredSource,
    TransferFailed,
    fetch_files,
)

STORED = Path(__file__).resolve().parents[2] / "scripts" / "docs" / "stored"
DAY = date(2023, 10, 10)
DATASETS = ("mrms_pass2_1hr", "mrms_v12")


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("the network was asked")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def switched(monkeypatch: pytest.MonkeyPatch, no_network: None) -> None:
    monkeypatch.setattr(source, "stored_files", STORED)


def ask(*days: date) -> Asked:
    return Asked(days, None, None, None, {}, None, None, lambda: datetime.now(UTC))


def unit_of(files: tuple[FoundFile, ...], dataset: str) -> dict:
    return {
        "unit": f"{dataset}-20231010",
        "dataset": dataset,
        "files": [item.to_data() for item in files],
        "most_bytes": sum(item.length for item in files),
    }


@pytest.mark.parametrize("dataset", DATASETS)
def test_a_stored_day_is_looked_up_and_retrieved_and_the_record_says_so(switched, tmp_path: Path, dataset: str):
    adapter = adapter_for(dataset)
    answer = adapter.look_up(ask(DAY))
    assert answer.holds == {DAY}
    assert len(answer.files) == 3

    with claimed(tmp_path, "one"):
        record = retrieve_unit(adapter, unit_of(answer.files, dataset), root=tmp_path, run="one", job="job", keep=False)

    for found, item in zip(answer.files, record.files, strict=True):
        assert item.address == f"stored-files:{STORED / found.name}"
        assert (tmp_path / item.path).read_bytes() == (STORED / found.name).read_bytes()


def test_a_held_file_is_recorded_as_stored_again(switched, tmp_path: Path):
    for run in ("one", "two"):
        adapter = adapter_for("mrms_v12")
        unit = unit_of(adapter.look_up(ask(DAY)).files, "mrms_v12")
        with claimed(tmp_path, run):
            record = retrieve_unit(adapter, unit, root=tmp_path, run=run, job="job", keep=True)
        assert all(item.address.startswith(f"stored-files:{STORED}") for item in record.files)


def test_the_mark_is_the_content_and_not_the_time_of_change(tmp_path: Path):
    (tmp_path / "a").write_bytes(b"abc")
    (first,) = StoredSource(tmp_path).list()
    assert first.mark == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad:3"
    assert first.length == 3
    (tmp_path / "a").write_bytes(b"abc")
    assert next(iter(StoredSource(tmp_path).list())) == first


def test_a_day_that_is_not_stored_is_absent(switched):
    answer = adapter_for("mrms_v12").look_up(ask(date(2023, 10, 11)))
    assert (answer.answered, answer.holds, answer.files, answer.failed) == ({date(2023, 10, 11)}, set(), (), ())


@pytest.mark.parametrize("address", ["s3://noaa-mrms-pds/there.bin", "outside", "gone"])
def test_a_file_that_is_not_stored_is_refused_and_nothing_is_fetched(tmp_path: Path, no_network, address: str):
    folder = tmp_path / "stored"
    folder.mkdir()
    (tmp_path / "there.bin").write_bytes(b"outside the folder")
    name = "there.bin"
    if address == "outside":
        address = str(tmp_path / name)
    elif address == "gone":
        address = str(folder / name)

    with pytest.raises(TransferFailed, match="not stored"):
        fetch_files(
            StoredSource(folder),
            [Listed(name, address, None, None)],
            tmp_path / "into",
            repetition=Repetition(),
            sleep=pytest.fail,
            clock=lambda: datetime.now(UTC),
        )
    assert list((tmp_path / "into").iterdir()) == []


def test_without_the_switch_the_source_is_asked_and_a_handed_in_one_goes_first(monkeypatch: pytest.MonkeyPatch):
    assert type(adapter_for("mrms_v12").source()).__name__ == "S3Source"

    monkeypatch.setattr(source, "stored_files", STORED)
    handed = LocalSource(STORED)
    assert adapter_for("mrms_v12", source=handed).source() is handed
