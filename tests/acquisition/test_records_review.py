"""Review tests of the raw store: a held file reused by a later unit, and records read once."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import claim_store, give_back
from hydro_fetch.acquisition.records import (
    RetrievedFile,
    held,
    history,
    missing_files,
    publish_unit,
)

DATA = b"alpha"
MARK = '"m1"'


def incoming(root: Path, run: str) -> RetrievedFile:
    rel = f"runs/{run}/incoming/a.grib2"
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(DATA)
    return RetrievedFile(
        name="a.grib2",
        address="https://example.invalid/a.grib2",
        retrieved_at="2026-12-29T20:00:00Z",
        length=len(DATA),
        sha256=hashlib.sha256(DATA).hexdigest(),
        mark=MARK,
        days=("2026-12-29",),
        area="conus",
        path=rel,
    )


@pytest.mark.parametrize(
    ("first_keep", "second_keep"),
    [(True, False), (False, False), (False, True)],
    ids=["kept-then-not-kept", "not-kept-of-another-run", "not-kept-then-kept"],
)
def test_publishing_a_held_file_leaves_the_earlier_record_its_bytes(tmp_path, first_keep, second_keep):
    root = tmp_path / "store"
    claim = claim_store(root, "run-a")
    first = publish_unit(claim, "mrms", "u1", [incoming(root, "run-a")], job="j", keep=first_keep)
    give_back(claim)

    claim = claim_store(root, "run-b")
    item = held(root, "mrms", "a.grib2", MARK)
    assert item is not None
    second = publish_unit(claim, "mrms", "u2", [item], job="j", keep=second_keep)

    assert missing_files(root, second) == []
    assert missing_files(root, first) == []


def test_a_process_reads_each_record_once(tmp_path, monkeypatch):
    root = tmp_path / "store"
    claim = claim_store(root, "run-a")
    for unit in ("u1", "u2"):
        publish_unit(claim, "mrms", unit, [incoming(root, "run-a")], job="j", keep=True)
    before = history(root, "mrms")

    reread = []
    real_read_bytes = Path.read_bytes

    def counting_read_bytes(path):
        data = real_read_bytes(path)
        if path.parent == root / "records" / "mrms":
            reread.append(path.name)
        return data

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    assert history(root, "mrms") == before
    assert reread == []
