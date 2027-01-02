"""The current maps against the old text, on inputs where no named difference applies.

The old text runs as the corpus tests lift it. With one cell for each area, where the cell that
holds the centre is the nearest one, both give the same series. Over cells of equal ground, the
mean weighted by ground and the old mean of equally counted cells are the same. The bounds are
fixed.
"""

from __future__ import annotations

import types
from typing import Any

import numpy as np
from shapely.geometry import box

from hydro_fetch.equivalence.lift_runner import Case, lift, run_lift
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Features
from hydro_fetch.reduction.apply import Map, apply_map
from hydro_fetch.reduction.maps import area_mean, one_cell

from ..corpus import reduction as corpus

# Relative difference between two means of the same cells, whose ground is measured.
MEAN_RELATIVE = 1e-12
GRID = Grid("EPSG:4326", (259.5, 261.5), (29.5, 31.5), 2, 2)
# The two cells of `GRID` along one parallel: the same ground.
ROW_CELLS = np.array([[260.0, 30.0], [261.0, 30.0]])


def _old(declaration: Any, picker: Any, case: str) -> dict[str, Any]:
    return dict(run_lift(corpus.ROOT, declaration, picker, case=case).outputs)


def _row_values() -> dict[str, Any]:
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00", "2015-01-01T00:10:00"],
        "latitude": np.array([30.0, 31.0]),
        "longitude": np.array([260.0, 261.0]),
        "cells": ROW_CELLS,
        "cell_values": np.array([[1.0, 2.5], [np.nan, 4.0], [0.25, 7.0]]),
        "flag": None,
    }


@lift(corpus.SERIES, supporting=(corpus.IEXT_IMPORTS,), cases={"row": Case(values=_row_values, build=corpus._r4_build)})
def _prepare_row(loaded):
    def exit_call(code=None):
        raise AssertionError(code)

    return (
        {},
        {"sys.exit": exit_call, "__utils": types.SimpleNamespace(__all__=()), "builtins._hydro_fetch_case": loaded},
    )


def _features(names: list[str], shapes: list[Any]) -> Features:
    return Features(tuple(names), tuple(shapes), "EPSG:4326", "the test", "")


def _applied(made: Map, values: np.ndarray) -> np.ndarray:
    """Apply a map to values (time, latitude, longitude) on `GRID`."""
    needed, cell = np.unique(made.row * GRID.nx + made.column, return_inverse=True)
    rows, columns = np.divmod(needed, GRID.nx)
    held = values[:, rows, columns]
    return apply_map(made, cell, {"rain": (held, None, None)}, {}, smallest_share=0.0, steps=())["rain"]


def _on_grid(series: np.ndarray, cells: np.ndarray) -> np.ndarray:
    """Return values (time, latitude, longitude) on `GRID` that hold the series of each cell."""
    values = np.zeros((len(series), GRID.ny, GRID.nx))
    for index, (x, y) in enumerate(cells):
        values[:, int(y - 30.0), int(x - 260.0)] = series[:, index]
    return values


def test_one_cell_for_each_area_takes_the_cells_and_series_of_the_old_text():
    case = corpus._r1_values_two()
    names = case["sub_names"]
    given = _features(names, [box(*bounds) for bounds in case["sub_bounds"]])
    made = one_cell(given, GRID)
    old = _old(corpus._prepare_nearest_cells, corpus._pick_nearest_cells, "two_subs")["cells_per_sub"]
    new = np.column_stack([made.x, made.y])
    changed = [name for name, was, now in zip(names, old, new, strict=True) if not np.array_equal(was, now)]
    assert changed == [], "the features whose cell changed"

    series = _old(corpus._prepare_series, corpus._pick_series_plain, "plain")
    # The old table holds a time that two files held once.
    values = _on_grid(series["series"], old)
    np.testing.assert_array_equal(_applied(made, values), series["series"])


def test_cells_of_equal_ground_give_the_mean_of_the_old_text():
    old = _old(_prepare_row, corpus._pick_series_plain, "row")
    made = area_mean(_features(["two_cells"], [box(259.5, 29.5, 261.5, 30.5)]), GRID)
    assert np.column_stack([made.x, made.y]).tolist() == ROW_CELLS.tolist()
    new = _applied(made, _on_grid(old["series"], ROW_CELLS))
    assert np.isfinite(old["rain_mean"]).all()
    np.testing.assert_allclose(new[:, 0], old["rain_mean"], rtol=MEAN_RELATIVE, atol=0)
