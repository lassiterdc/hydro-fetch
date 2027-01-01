"""The checked store: a part that is missing or was not planned stops the read and is never fill."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest
import xarray as xr
import zarr

from hydro_fetch.acquisition.checked_store import CheckedStore, MissingPart, UnplannedPart

from .test_aorc import PART, Flow, open_rain, source

__all__ = ["source"]  # the fixture

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def make(root: Path, *, planned=("a/0", "a/1"), held=("a/0", "a/1")) -> CheckedStore:
    """A store of one array of two parts beside its descriptions."""
    group = zarr.open_group(root / "data", mode="w", zarr_format=2)
    array = group.create_array("a", shape=(4,), chunks=(2,), dtype="<i2", fill_value=-1)
    array[:] = np.arange(4)
    array.attrs["_ARRAY_DIMENSIONS"] = ["x"]
    zarr.consolidate_metadata(root / "data", zarr_format=2)
    keys = [".zgroup", ".zattrs", ".zmetadata"]
    files = {key: f"data/{key}" for key in (*keys, *held)}
    return CheckedStore(root, (*keys, *planned), files)


def open_array(store: CheckedStore) -> xr.DataArray:
    return xr.open_zarr(store, chunks=None, consolidated=True, mask_and_scale=False)["a"]


def test_planned_parts_are_read(tmp_path: Path):
    assert open_array(make(tmp_path)).values.tolist() == [0, 1, 2, 3]


def test_a_planned_part_without_a_file_is_named(tmp_path: Path):
    array = open_array(make(tmp_path, held=("a/0",)))

    with pytest.raises(MissingPart, match="a/1"):
        array.load()


@pytest.mark.parametrize("gone", [("a/1",), ("a/0", "a/1")], ids=["one", "several"])
def test_a_part_that_disappears_after_opening_stops_the_read(tmp_path: Path, gone):
    array = open_array(make(tmp_path))
    for key in gone:
        (tmp_path / "data" / key).unlink()

    with pytest.raises(MissingPart, match="a/"):
        array.load()


def test_a_part_that_was_not_planned_is_refused(tmp_path: Path):
    array = open_array(make(tmp_path, planned=("a/0",), held=("a/0",)))

    assert array[:2].values.tolist() == [0, 1]
    with pytest.raises(UnplannedPart, match="a/1"):
        array[2:].load()


def test_a_retrieved_input_refuses_the_cells_outside_its_parts(tmp_path: Path, source: Path):
    flow = Flow(tmp_path, source)
    plan = flow.plan(date(2024, 12, 28))
    records = flow.retrieve(plan, "one")
    whole = open_rain(flow.root, plan, records, None)

    with pytest.raises(UnplannedPart, match=PART.format(0, 17)):
        whole.isel(time=0, latitude=1800, longitude=4500).load()
