"""The readers of GRIB2 files and zarr stores, on small files in the form of the sources."""

from __future__ import annotations

import gzip
from datetime import datetime

import numpy as np
import pytest

from hydro_fetch.acquisition.checked_store import CheckedStore
from hydro_fetch.normalization.readers import SourceFileError, grib2
from tests.normalization import made_up

TIMES = [datetime(2024, 1, 1, 0, 0), datetime(2024, 1, 1, 0, 2)]


def field(number: int = 0) -> np.ndarray:
    """Values in steps of 0.1 with both codes, each cell its own."""
    values = np.round(np.arange(made_up.ROWS * made_up.COLUMNS).reshape(made_up.ROWS, made_up.COLUMNS) * 0.1, 1)
    values += number
    values[0, 0], values[0, 1] = -3, -1
    return values


def radar_files(root, **grid):
    return [
        made_up.write_grib2(made_up.grib2_name(root, time), time, field(number), **grid)
        for number, time in enumerate(TIMES)
    ]


def parts(values: np.ndarray) -> np.ndarray:
    return np.round(values * 10).astype("<i2")


def count_parts(monkeypatch) -> list[str]:
    """Record every key of the field that a checked store is asked for."""
    read: list[str] = []
    original = CheckedStore._path

    def recording(self, key):
        if key.startswith("APCP_surface/") and not key.split("/")[1].startswith("."):
            read.append(key)
        return original(self, key)

    monkeypatch.setattr(CheckedStore, "_path", recording)
    return read


def test_grib2_gives_the_numbers_of_the_file_on_the_registered_grid_and_decodes_when_asked(tmp_path, monkeypatch):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    paths = radar_files(root)
    before = sorted(root.rglob("*"))
    decoded = []
    original = grib2.eccodes.codes_get_values
    monkeypatch.setattr(grib2.eccodes, "codes_get_values", lambda h: decoded.append(1) or original(h))

    data = made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, paths[::-1]))

    assert decoded == []
    assert data["number"].dims == ("time", "latitude", "longitude")
    assert list(data.time.values) == [np.datetime64(time, "ns") for time in TIMES]
    assert [str(name).rsplit("_", 1)[1] for name in data.source_file.values] == [
        "20240101-000000.grib2.gz",
        "20240101-000200.grib2.gz",
    ]
    assert data.longitude.values[0] == -129.995 and data.latitude.values[0] == 54.995
    np.testing.assert_allclose(data["number"].isel(time=1).values, field(1), rtol=0, atol=1e-9)
    assert decoded == [1]
    assert sorted(root.rglob("*")) == before


@pytest.mark.parametrize("west", [230.005, -129.995], ids=["from-0-to-360", "from-minus-180"])
def test_grib2_files_that_count_longitudes_either_way_give_equal_coordinates(tmp_path, west):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    data = made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, radar_files(root, west=west)))
    assert data.longitude.values[0] == -129.995 and data.longitude.values[-1] == -129.885


@pytest.mark.parametrize("dataset", ["mrms_v12", "aorc"])
def test_a_reader_passed_to_open_input_gives_the_cells_of_the_rectangle(tmp_path, monkeypatch, dataset):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    grid = setup.grid(dataset)
    cell = (grid.x[1] - grid.x[0]) / grid.nx
    # Inside columns 5 and 6 and rows 1 and 2, counted from the west and the north.
    rectangle = (grid.x[0] + 5.5 * cell, grid.y[1] - 2.5 * cell, grid.x[0] + 6.5 * cell, grid.y[1] - 1.5 * cell)
    if dataset == "aorc":
        # The store counts its rows from the south.
        south_up = np.stack([parts(field(hour))[::-1] for hour in range(2)])
        paths = made_up.write_aorc(root, 2024, south_up)
        read = count_parts(monkeypatch)
    else:
        paths = radar_files(root)

    data = made_up.opened(setup, dataset, root, paths, rectangle).data

    if dataset == "aorc":
        assert read == []
    wanted = field(1)[1:3, 5:7]
    np.testing.assert_allclose(
        data["number"].isel(time=1).values, parts(wanted) if dataset == "aorc" else wanted, rtol=0, atol=1e-9
    )
    if dataset == "aorc":
        # Rows 5 and 6 from the south and columns 5 and 6 lie in the parts 1.1 of one time part.
        assert set(read) == {"APCP_surface/0.1.1"}


def test_the_stores_of_two_years_are_joined_in_time_without_reading(tmp_path, monkeypatch):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    values = np.stack([parts(field(hour))[::-1] for hour in range(2)])
    paths = made_up.write_aorc(root, 2025, values + 1) + made_up.write_aorc(root, 2024, values, first_hour=8782)
    read = count_parts(monkeypatch)
    data = made_up.reader_of(setup, "aorc")(made_up.input_files(root, paths))
    assert read == []
    assert list(data.source_file.values) == ["2024.zarr"] * 2 + ["2025.zarr"] * 2
    assert list(data.time.values[1:3]) == [np.datetime64("2024-12-31T23", "ns"), np.datetime64("2025-01-01T00", "ns")]
    np.testing.assert_array_equal(data["number"].isel(time=2).values, values[0][::-1] + 1)


def test_a_pass2_file_given_as_the_rate_is_refused_with_both_field_numbers(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    path = made_up.write_grib2(made_up.grib2_name(root, TIMES[0]), TIMES[0], field(), number=37)
    with pytest.raises(SourceFileError, match=f"{path.name}: .*number 37, .*209/6/1"):
        made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, [path]))


def test_a_header_time_that_differs_from_the_file_name_is_refused(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    path = made_up.write_grib2(made_up.grib2_name(root, TIMES[0]), TIMES[1], field())
    with pytest.raises(SourceFileError, match=f"{path.name}: the header states the time"):
        made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, [path]))


def test_a_grib2_grid_off_its_pattern_is_refused(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    with pytest.raises(SourceFileError, match="off by 0.001"):
        made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, radar_files(root, north=54.996)))


@pytest.mark.parametrize(
    "spoil",
    [
        lambda data: data[: len(data) // 2],
        lambda data: gzip.compress(gzip.decompress(data)[:-10]),
        lambda data: b"not a file",
    ],
    ids=["cut-gzip", "cut-message", "no-gzip"],
)
def test_a_grib2_file_that_is_cut_short_or_cannot_be_unpacked_is_refused_by_name(tmp_path, spoil):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    path = radar_files(root)[0]
    path.write_bytes(spoil(path.read_bytes()))
    with pytest.raises(SourceFileError, match=path.name):
        made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, [path]))


@pytest.mark.parametrize(
    ("attrs", "entry"),
    [
        ({"units": "mm"}, "unit"),
        ({"scale_factor": 0.1}, "step"),
        ({"missing_value": -9999}, "code"),
        ({"add_offset": 1.0}, "offset"),
    ],
)
def test_a_store_with_another_unit_step_or_code_is_refused(tmp_path, attrs, entry):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    paths = made_up.write_aorc(root, 2024, parts(field())[None], attrs=attrs)
    with pytest.raises(SourceFileError, match=f"2024.zarr: APCP_surface states the {entry}"):
        made_up.reader_of(setup, "aorc")(made_up.input_files(root, paths))
