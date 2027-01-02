"""Made-up gridded products of whole days, and the features that are cut from their grid."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr
from shapely.geometry import box, mapping
from shapely.geometry.base import BaseGeometry

from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.options import resolve
from hydro_fetch.product.record import Retrieval
from hydro_fetch.query.region import Features

RUN = RunContext("code", "config")
# Cells of a hundredth of a degree, six across and five up.
GRID = Grid("EPSG:4326", (-76.31, -76.25), (36.83, 36.88), 6, 5)
AORC = "aorc"
MRMS = "mrms_pass2_1hr"
RATE = "mrms_v12"


def day(number: int) -> date:
    return date(2026, 1, number)


def cell_box(column: float, row: float, across: float = 1.0, up: float = 1.0, grid: Grid = GRID) -> BaseGeometry:
    """Return a box given in cells of the grid from its west and south edge."""
    dx, dy = (grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny
    return box(
        grid.x[0] + column * dx,
        grid.y[0] + row * dy,
        grid.x[0] + (column + across) * dx,
        grid.y[0] + (row + up) * dy,
    )


def digest(names: Sequence[str], shapes: Sequence[BaseGeometry]) -> str:
    content = [{"name": name, "shape": mapping(shape)} for name, shape in zip(names, shapes, strict=True)]
    return hashlib.sha256(canonical_bytes(content)).hexdigest()


def features(shapes: Mapping[str, BaseGeometry]) -> Features:
    names, found = tuple(shapes), tuple(shapes.values())
    return Features(names, found, "EPSG:4326", "the test", digest(names, found))


def way(option: str, given: Features, smallest_share: float = 0.0) -> MethodStep:
    return resolve("cell_to_feature", option, {"smallest_share": smallest_share, "features_digest": given.digest})


def hours(first: date, count: int, per_day: int = 24) -> np.ndarray:
    """Return the ends of the periods of `count` days."""
    start = np.datetime64(first, "m")
    step = 24 * 60 // per_day
    return (start + np.arange(1, count * per_day + 1) * step).astype("datetime64[ns]")


def centres(grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    dx, dy = (grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny
    return grid.x[0] + (np.arange(grid.nx) + 0.5) * dx, grid.y[0] + (np.arange(grid.ny) + 0.5) * dy


def gridded(
    target: Path,
    times: np.ndarray,
    variables: Mapping[str, tuple[np.ndarray, str, str]],
    *,
    grid: Grid = GRID,
    dataset: str = AORC,
    timestep: str = "PT1H",
    position: str = "interval_end",
    attrs: Mapping[str, Mapping[str, Any]] | None = None,
    columns: slice | None = None,
    rows: slice | None = None,
    lost: Sequence[date] = (),
    files: Sequence[tuple[str, date, str, str]] = (),
) -> Path:
    """Write a product on a grid, as retrieval would.

    `variables` maps a name to its values (time, y, x), or (time,), its kind and its unit. `rows`
    are counted from the south, and the product holds them from north to south. `files` names the
    source files as (name, day, area, mark); without it one made-up file stands for them.
    """
    x, y = centres(grid)
    columns, rows = columns or slice(None), rows or slice(None)
    data = xr.Dataset(coords={"time": times, "latitude": y[rows][::-1], "longitude": x[columns]})
    data["latitude"].attrs = {"units": "degrees_north", "standard_name": "latitude"}
    data["longitude"].attrs = {"units": "degrees_east", "standard_name": "longitude"}
    for name, (values, _, _) in variables.items():
        values = np.asarray(values)
        dims = ("time", "latitude", "longitude") if values.ndim == 3 else ("time",)
        if values.ndim == 3:
            values = values[:, rows, columns][:, ::-1]
        data[name] = (dims, values, dict((attrs or {}).get(name, {})))
        if values.dtype.kind == "i":
            data[name].encoding["_FillValue"] = np.iinfo(values.dtype).min
    area = {"crs": "EPSG:4326", "geometry": mapping(box(grid.x[0], grid.y[0], grid.x[1], grid.y[1]))}
    first, last = (str((t - np.timedelta64(1, "ns")).astype("datetime64[D]")) for t in (times[0], times[-1]))
    extent = {
        "valid_time": [f"{np.datetime_as_string(t, unit='s')}Z" for t in (times[0], times[-1])],
        "horizontal": area,
    }
    physical = {
        "units": {name: unit for name, (_, _, unit) in variables.items()},
        "quantity_kind": {name: kind for name, (_, kind, _) in variables.items()},
        "timestep": timestep,
        "timezone": "UTC",
        "crs": grid.crs,
        "time_stamp_position": position,
    }
    named = [(name, (str(on), str(on)), covered, mark) for name, on, covered, mark in files]
    retrievals = [
        Retrieval(f"https://example.org/{name}", "2026-02-02T00:00:00Z", 10, "0" * 64, dataset, name, *rest)
        for name, *rest in named or [(target.name, (first, last), "c", "m")]
    ]
    version = "1.1" if dataset == AORC else "12"
    quantity = "rainfall_rate" if dataset == RATE else "rainfall"
    origin = FromRequest(
        SourceEntry(dataset, version, "analysis"),
        retrievals,
        (),
        {dataset: list(lost)} if lost else {},
        {name: quantity for name, (_, kind, _) in variables.items() if kind != "none"},
    )
    artifact = Artifact(data, target, "grid", "netcdf", extent, extent, list(variables), physical=physical)
    return emit(artifact, origin=origin, run_context=RUN)


def requested(days: Sequence[date]) -> dict[str, Any]:
    area = {"crs": "EPSG:4326", "geometry": mapping(box(GRID.x[0], GRID.y[0], GRID.x[1], GRID.y[1]))}
    end = days[1] + timedelta(days=1)
    return {"valid_time": [f"{days[0]}T01:00:00Z", f"{end}T00:00:00Z"], "horizontal": area}


def load(path: Path) -> xr.Dataset:
    with open_artifact(path) as data:
        return data.load()
