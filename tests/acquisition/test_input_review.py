"""Reviewer tests of ``open_input`` and ``cut``: cut-short files, coordinates-only names, closing, y-axis edges."""

from __future__ import annotations

from fractions import Fraction

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.acquisition.input import InputDescription, InputError, OutsideGrid, cut, open_input
from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, append

DAY = "2026-12-29"


def make_store(root, *, content: bytes, recorded_length: int) -> InputDescription:
    (root / "files").mkdir(parents=True)
    (root / "files" / "a.nc").write_bytes(content)
    item = RetrievedFile(
        name="a.nc",
        address="https://example.invalid/a.nc",
        retrieved_at="2026-12-29T20:00:00Z",
        length=recorded_length,
        sha256="0" * 64,
        mark=None,
        days=(DAY,),
        area="conus",
        path="files/a.nc",
    )
    entry = RetrievalRecord(
        archive="mrms", unit="u1", claim=1, run="run-a", job="job-a", kept=True, previous=None, files=(item,)
    )
    append(root, "mrms", entry, 1)
    return InputDescription(store="raw", archive="mrms", records=(1,), days=(DAY,))


def test_a_file_shorter_than_its_record_is_refused_as_missing(tmp_path):
    description = make_store(tmp_path, content=b"cut", recorded_length=100)
    called = []
    with pytest.raises(InputError, match="a.nc"):
        open_input(description, stores={"raw": tmp_path}, reader=called.append)
    assert called == []


def test_coordinates_only_dataset_with_named_spatial_dimensions_is_cut():
    centres = np.arange(10, dtype=np.float64)
    grid = (
        xr.Dataset(coords={"northing": centres, "easting": centres})
        .rio.write_crs("EPSG:32617")
        .rio.set_spatial_dims("easting", "northing")
    )
    out = cut(grid, (1.6, 4.6, 3.4, 6.4))
    assert out.easting.values.tolist() == [2.0, 3.0]
    assert out.northing.values.tolist() == [5.0, 6.0]


def test_the_opened_dataset_is_closed_when_the_cut_is_refused(tmp_path):
    description = make_store(tmp_path, content=b"ok", recorded_length=2)
    description = InputDescription(
        store="raw", archive="mrms", records=(1,), days=description.days, rectangle=(100.0, 100.0, 101.0, 101.0)
    )
    centres = np.arange(4, dtype=np.float64)
    data = xr.Dataset(coords={"latitude": centres, "longitude": centres}).rio.write_crs("EPSG:4326")
    closed = []
    data.set_close(lambda: closed.append(True))
    with pytest.raises(OutsideGrid):
        open_input(description, stores={"raw": tmp_path}, reader=lambda _files: data)
    assert closed == [True]


@pytest.mark.parametrize("falling", [False, True], ids=["rising", "falling"])
def test_latitude_sides_on_the_next_double_beyond_an_edge_keep_the_cell(falling):
    step = Fraction(1, 120)
    lat = 40.0 + (1 / 120) * np.arange(500, dtype=np.float64)
    grid = xr.Dataset(coords={"latitude": lat[::-1].copy() if falling else lat, "longitude": lat.copy()}).rio.write_crs(
        "EPSG:4326"
    )

    def edge(k: int) -> float:
        return float(Fraction(40) + (k - Fraction(1, 2)) * step)

    for k0, k1 in [(7, 31), (101, 350), (222, 499)]:
        on = cut(grid, (edge(5), edge(k0), edge(9), edge(k1)))
        beyond = cut(grid, (edge(5), np.nextafter(edge(k0), -np.inf), edge(9), np.nextafter(edge(k1), np.inf)))
        assert sorted(on.latitude.values.tolist()) == lat[k0:k1].tolist()
        assert sorted(beyond.latitude.values.tolist()) == lat[k0 - 1 : k1 + 1].tolist()
