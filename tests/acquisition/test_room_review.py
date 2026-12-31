"""Clearing a unit leaves the recorded files of the other archives of the run."""

from __future__ import annotations

import hashlib

from hydro_fetch.acquisition.claim import claim_store
from hydro_fetch.acquisition.records import RetrievedFile, clear_unit, publish_unit


def test_clear_unit_keeps_a_file_another_archive_records_under_the_same_name(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    folder = clear_unit(claim, "aorc", "u1", ["day.bin"])
    (folder / "day.bin").write_bytes(b"alpha")
    item = RetrievedFile(
        name="day.bin",
        address="https://example.invalid/day.bin",
        retrieved_at="2026-12-29T20:00:00Z",
        length=5,
        sha256=hashlib.sha256(b"alpha").hexdigest(),
        mark=None,
        days=(),
        area="conus",
        path=(folder / "day.bin").relative_to(root).as_posix(),
    )
    recorded = root / publish_unit(claim, "aorc", "u1", [item], job="j1", keep=False).files[0].path

    clear_unit(claim, "mrms", "u1", ["day.bin"])

    assert recorded.read_bytes() == b"alpha"
