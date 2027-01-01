"""Average, nearest and bilinear in fixed blocks, and the share of area of each target cell."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import resolve
from hydro_fetch.resampling.grids import Window
from hydro_fetch.resampling.share import ResamplingError, Sampled

METHODS = ("average", "nearest", "bilinear")
CRS = "EPSG:4326"


def grid(nx: int, ny: int, cell: float = 1.0, left: float = 0.0, bottom: float = 0.0, crs: str = CRS) -> Grid:
    return Grid(crs, (left, left + nx * cell), (bottom, bottom + ny * cell), nx, ny)


def held(values: Any, on: Grid, columns: slice | None = None, rows: slice | None = None, **facts: Any) -> Sampled:
    """Return the cells `rows` and `columns` of `on`, counted from its top and left, as a request holds them."""
    dx, dy = (on.x[1] - on.x[0]) / on.nx, (on.y[1] - on.y[0]) / on.ny
    columns, rows = columns or slice(None), rows or slice(None)
    coords = {
        "time": np.array(["2026-01-01T00:00"], dtype="datetime64[ns]"),
        "y": (on.y[1] - (np.arange(on.ny) + 0.5) * dy)[rows],
        "x": (on.x[0] + (np.arange(on.nx) + 0.5) * dx)[columns],
    }

    def array(data: Any) -> xr.DataArray | None:
        if data is None:
            return None
        return xr.DataArray(np.asarray(data, dtype="float64")[None, rows, columns], coords, ("time", "y", "x"))

    return Sampled(
        array(values),
        array(facts.get("time_share")),
        array(facts.get("area_share")),
        "rate",
        "mm/h",
        "PT1H",
        "interval_start",
        grid=on,
        steps=facts.get("steps", ()),
    )


def put(
    given: Sampled, target: Grid, method: str = "average", share: float = 0.0, block: int = 10, **wanted: Any
) -> tuple[np.ndarray, np.ndarray]:
    """Return the values and shares of area of `given` on the wanted cells of `target`."""
    settings = {"smallest_share": share, "block_cells": block}
    if method == "bilinear":
        settings["margin_cells"] = block + 20
    step = resolve("spatial_method", method, settings)
    from hydro_fetch.product.options import implementation

    out = implementation(step)(given, Window(target, **wanted), **step.settings)
    return out.values.values[0], out.area_share.values[0]


def rain(ny: int, nx: int) -> np.ndarray:
    values = np.random.default_rng(1).gamma(0.5, 6.0, (ny, nx))
    values[np.random.default_rng(2).random((ny, nx)) < 0.02] = np.nan
    return values


def overlaps(source: Grid, target: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Return the overlap of the cells along rows (from the top) and columns, as (target, input) lengths."""

    def along(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        return np.clip(np.minimum(a[1:, None], b[None, 1:]) - np.maximum(a[:-1, None], b[None, :-1]), 0, None)

    rows = along(
        np.linspace(-target.y[1], -target.y[0], target.ny + 1), np.linspace(-source.y[1], -source.y[0], source.ny + 1)
    )
    columns = along(np.linspace(*target.x, target.nx + 1), np.linspace(*source.x, source.nx + 1))
    return rows, columns


@pytest.mark.parametrize("cell", [5 / 6, 6 / 5, 4.3])
def test_the_average_is_the_mean_weighted_by_the_shared_area(cell):
    source = grid(40, 40)
    target = grid(int(42 // cell), int(42 // cell), cell, left=-1.3, bottom=-0.7)
    values = rain(40, 40)

    found, share = put(held(values, source), target)

    rows, columns = overlaps(source, target)
    valid = np.isfinite(values).astype("float64")
    area = rows @ valid @ columns.T
    with np.errstate(invalid="ignore"):
        exact = rows @ np.nan_to_num(values) @ columns.T / area
    np.testing.assert_allclose(share, area / cell**2, atol=1e-9)
    np.testing.assert_allclose(found, np.where(area > 0, exact, np.nan), atol=1e-9)


@pytest.mark.parametrize("cell", [4 / 5, 6 / 5])
@pytest.mark.parametrize("method", METHODS)
def test_a_cell_has_the_same_bits_in_every_request(method, cell):
    source, values = grid(45, 45), rain(45, 45)
    target = grid(int(45 / cell), int(45 / cell), cell)
    dx = cell
    x = target.x[0] + (np.arange(target.nx) + 0.5) * dx
    y = target.y[1] - (np.arange(target.ny) + 0.5) * dx
    whole, share = put(held(values, source), target, method)

    # Two requests of other position and size; each holds the input cells its result needs.
    for rows, columns in ((slice(6, 20), slice(7, 24)), (slice(9, 14), slice(12, 17))):
        low = [max(int(part.start * cell) - 12, 0) for part in (rows, columns)]
        high = [int(part.stop * cell) + 12 for part in (rows, columns)]
        given = held(values, source, slice(low[1], high[1]), slice(low[0], high[0]))
        part, part_share = put(given, target, method, x=x[columns], y=y[rows])
        np.testing.assert_array_equal(part, whole[rows, columns])
        np.testing.assert_array_equal(part_share, share[rows, columns])

    # Among the compared cells some take input from two blocks and from four.
    along = np.array([(np.floor(k * cell + 1e-6) // 10, np.ceil((k + 1) * cell - 1e-6) - 1) for k in range(7, 24)])
    assert np.any(along[:, 1] // 10 > along[:, 0])


def test_the_coordinates_may_ascend_as_they_descend():
    source, values = grid(20, 20), rain(20, 20)
    target = grid(8, 8, 2.5)
    given = held(values, source)
    flipped = Sampled(
        given.values.isel(y=slice(None, None, -1)), None, None, "rate", "mm/h", "PT1H", "interval_start", grid=source
    )

    down, _ = put(given, target)
    up, _ = put(flipped, target)

    np.testing.assert_array_equal(up, down[::-1])


def test_cells_outside_and_half_outside_say_their_share():
    # Target cells of 2: the first lies outside the input, the second half in it, the third inside.
    source = grid(4, 2, left=1.0)
    target = grid(3, 1, 2.0, left=-2.0)
    target = Grid(CRS, (-2.0, 4.0), (0.0, 2.0), 3, 1)

    found, share = put(held(np.full((2, 4), 4.0), source), target, share=0.5)

    np.testing.assert_allclose(share[0], [0.0, 0.5, 1.0])
    assert np.isnan(found[0, 0]) and found[0, 1:].tolist() == [4.0, 4.0]
    found, _ = put(held(np.full((2, 4), 4.0), source), target, share=0.0)
    assert np.isnan(found[0, 0])


@pytest.mark.parametrize("method", ["nearest", "bilinear"])
def test_a_share_that_passes_does_not_define_a_missing_centre(method):
    values = np.full((6, 6), 2.0)
    values[1, 1] = np.nan
    source, target = grid(6, 6), grid(2, 2, 3.0)

    found, share = put(held(values, source), target, method, share=0.5)

    assert np.isnan(found[0, 0]) and share[0, 0] == pytest.approx(8 / 9)
    assert np.all(np.isfinite(found[1]))


@pytest.mark.parametrize("cell", [0.8, 40.0])
def test_bilinear_covers_cells_from_below_one_to_forty_input_cells(cell):
    source = grid(80, 80)
    found, _ = put(held(np.full((80, 80), 3.0), source), grid(2, 2, cell), "bilinear")
    np.testing.assert_allclose(found, 3.0)


def test_bilinear_refuses_a_wider_cell():
    with pytest.raises(ResamplingError, match="40"):
        put(held(np.ones((90, 90)), grid(90, 90)), grid(2, 2, 41.0), "bilinear")


def test_a_cell_measured_in_part_counts_where_it_lies_whole():
    # Two input cells in one target cell: 4 measured for 1, 8 measured for 0.5.
    source, target = grid(2, 1), Grid(CRS, (0.0, 2.0), (0.0, 1.0), 1, 1)
    given = held([[4.0, 8.0]], source, area_share=[[1.0, 0.5]])

    found, share = put(given, target, share=0.7)

    assert found[0, 0] == pytest.approx(16 / 3) and share[0, 0] == pytest.approx(0.75)
    assert np.isnan(put(given, target, share=0.8)[0][0, 0])


@pytest.mark.parametrize("method", METHODS)
def test_a_cell_measured_in_part_and_cut_by_a_border_counts_on_neither_side(method):
    source, target = grid(3, 1), Grid(CRS, (0.0, 3.0), (0.0, 1.0), 2, 1)
    given = held([[4.0, 8.0, 4.0]], source, area_share=[[1.0, 0.5, 1.0]])

    _, share = put(given, target, method)

    np.testing.assert_allclose(share[0], [2 / 3, 2 / 3])


@pytest.mark.parametrize(
    ("target", "message"),
    [
        (grid(2, 2, crs="EPSG:4269"), "EPSG:4326.*EPSG:4269"),
        (grid(2, 2, left=50.0), "no ground"),
    ],
)
def test_a_target_that_cannot_be_served_is_refused(target, message):
    with pytest.raises(ResamplingError, match=message):
        put(held(np.ones((4, 4)), grid(4, 4)), target)


def test_coordinates_off_the_grid_and_turned_grids_are_refused():
    given = held(np.ones((4, 4)), grid(4, 4))
    off = Sampled(
        given.values.assign_coords(x=given.values.x + 0.25),
        None,
        None,
        "rate",
        "mm/h",
        "PT1H",
        "interval_start",
        grid=given.grid,
    )
    with pytest.raises(ResamplingError, match="declared grid"):
        put(off, grid(2, 2, 2.0))
    turned = Sampled(
        given.values.drop_vars(["x", "y"]), None, None, "rate", "mm/h", "PT1H", "interval_start", grid=given.grid
    )
    with pytest.raises(ResamplingError):
        put(turned, grid(2, 2, 2.0))
