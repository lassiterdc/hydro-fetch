"""One file of each archive of older MRMS, checked by its GRIB2 header and removed.

Runs only with ``HYDRO_FETCH_LIVE=1``. It fails while an archive is closed, and the dataset stays
``enabled_future`` until it passes. The header of a GRIB2 message does not carry the version of MRMS,
so the version is checked only as far as the day of the file: before the first day of version 12.
"""

from __future__ import annotations

import gzip
import os
import struct
import tarfile
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hydro_fetch.acquisition.source import Asked
from hydro_fetch.acquisition.sources.older_mrms import MrmsIowaState, MrmsReanalysis
from hydro_fetch.acquisition.transfer import Listed, Repetition, fetch_files
from hydro_fetch.product.options import load_registry

pytestmark = pytest.mark.skipif(os.environ.get("HYDRO_FETCH_LIVE") != "1", reason="set HYDRO_FETCH_LIVE=1")


def header(message: bytes) -> dict[str, object]:
    """Read edition, reference time and latitude/longitude grid from the sections of a GRIB2 message."""
    assert message[:4] == b"GRIB"
    facts: dict[str, object] = {"discipline": message[6], "edition": message[7]}
    position = 16
    while message[position : position + 4] != b"7777":
        length, number = struct.unpack_from(">IB", message, position)
        section = message[position : position + length]
        if number == 1:
            year, month, day, hour, minute, second = struct.unpack_from(">HBBBBB", section, 12)
            facts["time"] = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
        if number == 3:
            assert struct.unpack_from(">H", section, 12)[0] == 0, "not a latitude and longitude grid"
            facts["cells"] = struct.unpack_from(">II", section, 30)
            lat, lon = struct.unpack_from(">II", section, 46)
            step_x, step_y = struct.unpack_from(">II", section, 63)
            facts["first"] = (lat / 1e6, lon / 1e6)
            facts["step"] = (step_x / 1e6, step_y / 1e6)
        if number >= 5:
            break
        position += length
    return facts


def check(packed: bytes, day: date) -> None:
    facts = header(gzip.decompress(packed))
    grid = load_registry().datasets["mrms_v12"].grid
    assert facts["edition"] == 2
    assert facts["cells"] == (grid.nx, grid.ny)
    assert facts["first"] == pytest.approx((54.995, 230.005))
    assert facts["step"] == pytest.approx((0.01, 0.01))
    time = facts["time"]
    assert time.date() == day
    assert day < load_registry().datasets["mrms_v12"].first_day
    assert (time.minute % 2, time.second) == (0, 0)


def asked(day: date) -> Asked:
    return Asked((day,), None, None, None, {}, None, None, lambda: datetime.now(UTC))


def fetch(adapter, item, folder: str) -> Path:
    listed = Listed(item.name, item.address, item.mark, item.length)
    [got] = fetch_files(
        adapter.source(),
        [listed],
        folder,
        repetition=Repetition(),
        sleep=lambda _: None,
        clock=lambda: datetime.now(UTC),
    )
    return Path(got.path)


def test_one_file_of_iowa_state_has_the_grid_and_time_step():
    day = date(2019, 6, 1)
    adapter = MrmsIowaState()
    answer = adapter.look_up(asked(day))
    assert answer.files, answer.failed
    with tempfile.TemporaryDirectory() as folder:
        check(fetch(adapter, answer.files[0], folder).read_bytes(), day)


def test_one_file_of_the_reanalysis_has_the_grid_and_time_step():
    day = date(2001, 4, 15)
    adapter = MrmsReanalysis()
    answer = adapter.look_up(asked(day))
    assert answer.files, answer.failed
    with tempfile.TemporaryDirectory() as folder, tarfile.open(fetch(adapter, answer.files[0], folder)) as archive:
        member = next(item for item in archive if item.isfile() and f"{day:%Y%m%d}-" in item.name)
        check(archive.extractfile(member).read(), day)
