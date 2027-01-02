"""Put the files a page starts with into a folder.

    python start_files.py FOLDER EXAMPLES NAME ...

A name is a file or folder of EXAMPLES (`docs/examples/`), or a file of `PRODUCTS`, a product or a
saved request, which is made here with the package. `run_pages.py` runs this in the environment of the steps, so the
products are made by the wheel that is tried. Their datasets are those of the registry of the
package, and their values are made up.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import Retrieval
from hydro_fetch.query import command


def _series(
    path: Path, dataset: str, version: str, arose: str, quantity: str, name: str, values: list, **facts
) -> None:
    """One series of three hours at the feature `A`, emitted as a retrieval of `dataset` would be."""
    stamps = pd.date_range("2024-01-01 00:00", periods=len(values), freq="h")
    data = xr.Dataset(
        {name: (("time", "feature"), np.asarray(values, dtype="float64").reshape(-1, 1))},
        coords={"time": stamps, "feature": ["A"]},
    )
    span = {"valid_time": [f"{stamps[0].isoformat()}Z", f"{stamps[-1].isoformat()}Z"]}
    artifact = Artifact(
        data,
        path,
        "time_series",
        "netcdf",
        span,
        span,
        [name],
        physical={"timestep": "PT1H", "timezone": "UTC", "crs": "EPSG:4326", **facts},
        extension={"feature_id": ["A"], "feature_authority": "NOAA CO-OPS"},
    )
    retrieved = Retrieval(
        "https://example.org/made-up.nc",
        "2024-01-02T00:00:00Z",
        10,
        "0" * 64,
        dataset,
        "made-up.nc",
        ("2024-01-01", "2024-01-01"),
        "a made-up file",
        "made-up",
    )
    origin = FromRequest(SourceEntry(dataset, version, arose), [retrieved], lost_days={}, quantities={name: quantity})
    emit(artifact, origin=origin, run_context=RunContext("start-files", "start-files"))


def _water(values: list[float]):
    def make(path: Path) -> None:
        _series(
            path,
            "tide_gage_level_1hr",
            "CO-OPS data API",
            "observed",
            "water_surface_elevation",
            "water",
            values,
            units="m",
            quantity_kind="level",
            time_stamp_position="instantaneous",
            datum="NAVD88",
        )

    return make


def _rain(path: Path) -> None:
    _series(
        path,
        "mrms_v12",
        "12",
        "observed",
        "rainfall_rate",
        "rain",
        [0.0, 4.0, 1.5],
        units="mm/h",
        quantity_kind="rate",
        time_stamp_position="interval_start",
    )


def _hourly_rain(path: Path) -> None:
    """Two days of hourly rain on four cells around the location of `_request`."""
    stamps = pd.date_range("2024-06-10 00:00", periods=48, freq="h")
    data = xr.Dataset(
        {"rain": (("time", "y", "x"), np.full((48, 2, 2), 0.5, dtype="float32"))},
        coords={"time": stamps, "y": [36.9, 36.8], "x": [-76.35, -76.25]},
    )
    west, south, east, north = -76.4, 36.75, -76.2, 36.95
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    extent = {
        "valid_time": [f"{stamps[0].isoformat()}Z", f"{stamps[-1].isoformat()}Z"],
        "horizontal": {"crs": "EPSG:4326", "geometry": {"type": "Polygon", "coordinates": [ring]}},
    }
    physical = {
        "units": "mm",
        "quantity_kind": "amount",
        "timestep": "PT1H",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": "interval_start",
    }
    artifact = Artifact(data, path, "grid", "netcdf", extent, extent, ["rain"], physical=physical)
    retrieved = Retrieval(
        "https://example.org/made-up.nc",
        "2024-07-01T00:00:00Z",
        10,
        "0" * 64,
        "mrms_pass2_1hr",
        "made-up.nc",
        ("2024-06-10", "2024-06-11"),
        "a made-up file",
        "made-up",
    )
    entry = SourceEntry("mrms_pass2_1hr", "12", "analysis")
    origin = FromRequest(entry, [retrieved], lost_days={}, quantities={"rain": "rainfall"})
    emit(artifact, origin=origin, run_context=RunContext("start-files", "start-files"))


def _request(path: Path) -> None:
    """The request that the command saves for a project whose entry `daily` adds up hourly rain."""
    days = ["2024-06-10", "2024-06-11"]
    # The last hour of a day is in a file of the next one, so the listing goes a day further.
    listed = [*days, "2024-06-12"]
    step = {"decision": "temporal_reducer", "option": "sum", "settings": {"timestep": "P1D", "smallest_share": 0.9}}
    project = {
        "location": {"points": "gages.geojson", "buffer": {"distance": 5, "unit": "km"}},
        "time": {"first": days[0], "last": days[-1]},
        "products": {
            "daily": {
                "quantity": "rainfall",
                "datasets": ["mrms_pass2_1hr"],
                "class": "grid",
                "timestep": "P1D",
                "steps": [step],
            }
        },
        "raw_store": "raw",
        "retain_raw": False,
        "stores_file": "stores.yaml",
    }
    point = {"type": "Point", "coordinates": [-76.29, 36.85]}
    listing = {
        "dataset": "mrms_pass2_1hr",
        "first": days[0],
        "last": listed[-1],
        "looked_up_at": "2024-07-01T12:00:00Z",
        "days": dict.fromkeys(listed, "published"),
        "files": [
            {
                "name": "made-up",
                "days": listed,
                "area": "POLYGON ((-77 36, -76 36, -76 37, -77 37, -77 36))",
                "mark": "made-up",
            }
        ],
    }
    with tempfile.TemporaryDirectory() as scratch:
        estate = Path(scratch)
        folder = estate / "domain" / "project"
        folder.mkdir(parents=True)
        (folder / "fetch.yaml").write_text(json.dumps(project), encoding="utf-8")
        features = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": point}]}
        (folder / "gages.geojson").write_text(json.dumps(features), encoding="utf-8")
        (folder / "stores.yaml").write_text(json.dumps({"stores": {"raw": "raw-retrieval"}}), encoding="utf-8")
        (estate / "machines").mkdir()
        machine = {"description": "made up", "outputs_root": str(estate), "stores": {"raw": str(estate)}}
        (estate / "machines" / "madeup.yaml").write_text(json.dumps(machine), encoding="utf-8")
        (estate / "listing.json").write_text(json.dumps(listing), encoding="utf-8")
        where = ["--estate", str(estate), "--machine", "madeup", "--coverage", str(estate / "listing.json")]
        if status := command.main(["domain", "project", *where, "--output", str(path)]):
            sys.exit(f"the request of the start files was refused with status {status}")


PRODUCTS = {
    "hourly_rain.nc": _hourly_rain,
    "request.json": _request,
    "sewells_point.nc": _water([1.0, 2.0, 3.0]),
    "first.nc": _water([1.0, 2.0, 3.0]),
    "second.nc": _water([1.0, 2.0, 3.5]),
    "rain_at_gages.nc": _rain,
}


def make(folder: Path, examples: Path, names: list[str]) -> None:
    for name in names:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if name in PRODUCTS:
            PRODUCTS[name](target)
        elif (examples / name).is_dir():
            shutil.copytree(examples / name, target, dirs_exist_ok=True)
        elif (examples / name).is_file():
            shutil.copyfile(examples / name, target)
        else:
            sys.exit(f"`{name}` is no file of {examples.name}/ and no product of start_files.py")


if __name__ == "__main__":
    make(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
