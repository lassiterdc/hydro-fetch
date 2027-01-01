"""One hourly file from the live bucket, removed again. Runs only with ``HYDRO_FETCH_LIVE=1``."""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.records import missing_files
from hydro_fetch.acquisition.retrieve import delete_unit, retrieve_unit
from hydro_fetch.acquisition.source import adapter_for

pytestmark = pytest.mark.skipif(os.environ.get("HYDRO_FETCH_LIVE") != "1", reason="set HYDRO_FETCH_LIVE=1")

DAY = date(2024, 6, 1)


def test_one_hourly_file_comes_from_the_bucket_and_is_gone_afterwards():
    adapter = adapter_for("mrms_pass2_1hr")
    # Not ``tmp_path``, which pytest keeps when a test fails.
    with tempfile.TemporaryDirectory() as folder:
        root, out = Path(folder) / "raw", Path(folder) / "out"
        _, found = look_up(adapter, DAY, DAY, root=root, run="live", folder=out, now=datetime.now(UTC))
        first = found.files[0]
        unit = {
            "unit": adapter.unit_of(first),
            "dataset": adapter.dataset,
            "files": [first.to_data()],
            "most_bytes": first.length,
        }
        with claimed(root, "live"):
            record = retrieve_unit(adapter, unit, root=root, run="live", job="test", keep=False)
            assert missing_files(root, record) == []
            delete_unit(unit, root=root, run="live")
        assert missing_files(root, record) == [first.name]
