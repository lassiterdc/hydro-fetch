"""Table of new code for the reduction system: the preserved rules against the old texts.

Each entry calls a preserved method and puts its result in the form of the old outputs. The old
outputs number the cells by their position in a table of the grid and the features by the order of
their file; those numbers are made here alone, from the coordinates in the map.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from shapely.geometry import Point, box

from hydro_fetch.equivalence.red_on_arrival import entry
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Features
from hydro_fetch.reduction import legacy
from hydro_fetch.reduction.apply import Map, ReductionError, apply_map

SCRIPT = "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py"
NEAREST_CELLS = f"{SCRIPT}:182-207"
NEAREST_AORC = f"{SCRIPT}:208-245"
SUBS_TABLE = f"{SCRIPT}:252-258"
SERIES = f"{SCRIPT}:261-294"
AORC_CSV = f"{SCRIPT}:295-299"
MRMS_CSV = f"{SCRIPT}:300-307"

# The projection written into the old script, and the settings that no value follows from.
PROJECTION = "EPSG:2284"
WAY = {"projection": PROJECTION, "through": "none"}


def _axis(values: np.ndarray) -> tuple[float, float, float]:
    """Return the edges and the step of the regular axis whose ascending centres are `values`."""
    step = float(values[1] - values[0]) if values.size > 1 else 1.0
    return float(values[0]) - step / 2, float(values[-1]) + step / 2, step


def _grid(longitude: Any, latitude: Any) -> Grid:
    x, y = np.asarray(longitude, dtype="float64"), np.asarray(latitude, dtype="float64")
    (west, east, _), (south, north, _) = _axis(x), _axis(y)
    return Grid("EPSG:4326", (west, east), (south, north), x.size, y.size)


def _features(names: Any, shapes: Any, crs: str) -> Features:
    return Features(tuple(str(name) for name in names), tuple(shapes), crs, "the old script", "")


def _places(data: Any, columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """Return the longitude and latitude of each cell, as the data states them."""
    return np.column_stack([data["longitude"].values[columns], data["latitude"].values[rows]])


def _first_of_each(columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """Return the features that are the first of their cell, in their order."""
    return np.sort(np.unique(np.column_stack([columns, rows]), axis=0, return_index=True)[1])


@entry(NEAREST_CELLS)
def _nearest_cells(inputs):
    data, subs = inputs["ds_rain"], inputs["gdf_subs"]
    grid = _grid(data["longitude"], data["latitude"])
    given = _features(range(len(subs)), subs.geometry, subs.crs)
    made = legacy.nearest_cell(given, grid, crs=subs.crs, **WAY)
    # The old table of cells runs through the longitudes and within each through the latitudes.
    position = made.column * grid.ny + made.row
    first = _first_of_each(made.column, made.row)
    return {
        "unique_ids": position[first],
        "unique_cells": _places(data, made.column[first], made.row[first]),
        "sub_ids": position,
        "cells_per_sub": _places(data, made.column, made.row),
    }


@entry(NEAREST_AORC)
def _nearest_aorc(inputs):
    mrms, aorc, subs = inputs["ds_mrms"], inputs["ds_aorc"], inputs["gdf_subs"]
    grid = _grid(aorc["longitude"], aorc["latitude"])
    cells, between = legacy.nearest(
        list(subs.geometry),
        subs.crs,
        grid,
        projection=PROJECTION,
        through=_grid(mrms["longitude"], mrms["latitude"]),
    )
    first = _first_of_each(*between)
    columns, rows = cells[0][first], cells[1][first]
    stop = legacy.DUPLICATE_CELLS if legacy.shares_a_cell(between, cells) else ""
    return {
        # The old table of AORC cells runs through the latitudes and within each through the longitudes.
        "aorc_ids": rows * grid.nx + columns,
        "aorc_cells": _places(aorc, columns, rows),
        "exit_calls": np.str_(stop),
    }


@entry(SUBS_TABLE)
def _subs_table(inputs):
    cells, names = inputs["df_mrms_at_subs"], inputs["gdf_subs"]["NAME"]
    grid = _grid(np.unique(cells["x_lon"]), np.unique(cells["y_lat"]))
    points = [Point(x, y) for x, y in zip(cells["x_lon"], cells["y_lat"], strict=True)]
    made = legacy.nearest_cell(_features(names, points, "EPSG:4326"), grid, **WAY)
    ids = {(x, y): number for number, x, y in zip(cells.index, cells["x_lon"], cells["y_lat"], strict=True)}
    return {
        "header": np.array(["", "subcatchment_id", "raingage_id"]),
        "subcatchment_ids": np.array(made.names, dtype=str),
        "raingage_ids": np.array([str(ids[centre]) for centre in zip(made.x, made.y, strict=True)]),
    }


def _applied(made: Map, grid: Grid, values: np.ndarray, flag: bool | None) -> dict[str, np.ndarray]:
    """Apply a preserved map to values (time, latitude, longitude), with a mark when one is given."""
    needed, cell = np.unique(made.row * grid.nx + made.column, return_inverse=True)
    rows, columns = np.divmod(needed, grid.nx)
    held = values[:, rows, columns]
    marks = {} if flag is None else {"flag": (np.full(held.shape, flag), {"flag": None})}
    return apply_map(made, cell, {"rain": (held, None, None)}, marks, smallest_share=0.0, steps=())


def _series(data: Any, cells: pd.DataFrame) -> dict[str, np.ndarray]:
    """Return the series of each cell of `cells`, their mean and the mark, as the old table held them."""
    times = data["time"].values
    # The old code read a time that two files held once.
    once = np.sort(np.unique(times, return_index=True)[1])
    rain = data["rainrate"]
    flag = bool(data["bias_corrected"].values[0]) if "bias_corrected" in data.coords else None
    if flag is not None:
        rain = rain.isel(bias_corrected=0)
    values = rain.transpose("time", "latitude", "longitude").values[once]
    grid = _grid(data["longitude"], data["latitude"])
    # A square within each cell of the table, which the preserved rules give that cell.
    half = min(_axis(data["longitude"].values)[2], _axis(data["latitude"].values)[2]) / 4
    squares = [box(x - half, y - half, x + half, y + half) for x, y in zip(cells["x_lon"], cells["y_lat"], strict=True)]
    given = _features(cells.index, squares, "EPSG:4326")
    each = _applied(legacy.nearest_cell(given, grid, **WAY), grid, values, None)
    together = _applied(legacy.cell_mean(given, grid, **WAY), grid, values, flag)
    out = {
        "times": np.datetime_as_string(times[once], unit="s"),
        "cell_ids": np.array(given.names, dtype=str),
        "series": each["rain"],
        "rain_mean": together["rain"][:, 0],
    }
    if flag is not None:
        out["bias_corrected"] = together["flag"][:, 0]
    return out


@entry(SERIES)
def _time_series(inputs):
    try:
        out = _series(inputs["ds_rain"], inputs["df_rain_at_subs_unique"])
    except ReductionError as exc:
        return {"exit_calls": np.str_(str(exc))}
    return {**out, "exit_calls": np.str_("")}


@entry(AORC_CSV)
@entry(MRMS_CSV)
def _series_file(inputs):
    return _series(inputs["ds"], inputs["df"])
