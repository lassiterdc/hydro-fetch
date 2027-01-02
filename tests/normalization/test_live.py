"""One real file of each MRMS product and one real day of AORC, removed again.

Runs only with ``HYDRO_FETCH_LIVE=1``.
"""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.input import InputDescription, open_input
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.records import history
from hydro_fetch.acquisition.retrieve import delete_unit, retrieve_unit
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.normalization.readers import grib2, zarr
from hydro_fetch.normalization.sources import describe
from hydro_fetch.product.options import load_registry

pytestmark = pytest.mark.skipif(os.environ.get("HYDRO_FETCH_LIVE") != "1", reason="set HYDRO_FETCH_LIVE=1")

DAY = date(2024, 9, 27)
# A few cells around Asheville, North Carolina.
POINT = (-82.56, 35.59, -82.55, 35.60)


def units_of(adapter, found, names):
    """The units that hold the files of ``names``, as a plan lists them."""
    units: dict[str, list] = {}
    for item in found.files:
        if item.name in names:
            units.setdefault(adapter.unit_of(item), []).append(item)
    return [
        {
            "unit": unit,
            "dataset": adapter.dataset,
            "files": [item.to_data() for item in files],
            "most_bytes": sum(item.length for item in files),
        }
        for unit, files in units.items()
    ]


@pytest.mark.parametrize("dataset", ["mrms_v12", "mrms_pass2_1hr", "aorc"])
def test_real_files_are_opened_matched_read_and_gone_afterwards(dataset):
    adapter = adapter_for(dataset)
    source = describe(dataset)
    grid = load_registry().datasets[dataset].grid
    reader = partial(
        (zarr if source.format == "zarr" else grib2).read,
        description=source,
        quantity=source.quantity,
        grid=grid,
    )
    rectangle = POINT if dataset == "aorc" else None
    # Not ``tmp_path``, which pytest keeps when a test fails.
    with tempfile.TemporaryDirectory() as folder:
        root, out = Path(folder) / "raw", Path(folder) / "out"
        _, found = look_up(
            adapter, DAY, DAY, rectangle=rectangle, root=root, run="live", folder=out, now=datetime.now(UTC)
        )
        if dataset == "aorc":
            west, south, east, north = POINT
            ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
            region = {"crs": "EPSG:4326", "geometry": {"type": "Polygon", "coordinates": [ring]}}
            names = adapter.needed(SimpleNamespace(region=region, days=(DAY,)), found)
        else:
            names = {next(item.name for item in found.files if "-120000." in item.name)}
        units = units_of(adapter, found, names)
        with claimed(root, "live"):
            try:
                for unit in units:
                    retrieve_unit(adapter, unit, root=root, run="live", job="test", keep=False)
                description = InputDescription(
                    store="raw",
                    archive=dataset,
                    records=tuple(range(1, len(history(root, dataset)) + 1)),
                    days=(DAY.isoformat(),),
                    rectangle=rectangle,
                )
                data = open_input(description, stores={"raw": root}, reader=reader).data
                values = data["number"].sel(time=slice(f"{DAY}T01", f"{DAY}T23")).values
                if dataset == "aorc":
                    assert data.sizes["latitude"] <= 3 and data.sizes["longitude"] <= 3
                    assert values.shape[0] == 23 and values.min() >= 0 and values.max() > 0
                else:
                    assert values.shape == (1, grid.ny, grid.nx)
                    assert data.longitude.values[-1] == -60.005 and data.latitude.values[-1] == 20.005
                    assert set(np.unique(values[values < 0])) <= set(source.codes)
            finally:
                for unit in units:
                    delete_unit(unit, root=root, run="live")
        assert not list(root.rglob("*.gz"))
        assert not list(root.rglob("APCP_surface/*"))
