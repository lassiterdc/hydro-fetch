"""Reviewer cases for the fill of a region: edges on cell borders, and points without a distance."""

from __future__ import annotations

import pytest
import shapely
from shapely.geometry import MultiPoint, Point, box

from hydro_fetch.product.grid import Grid
from hydro_fetch.query.extent import Extent, resolve_extent
from hydro_fetch.query.region import Location, region_on

_GRID = Grid("EPSG:4326", (-130.0, -70.0), (20.0, 40.0), 6000, 2000)


def test_an_edge_on_a_row_border_counts_no_cell_of_the_next_row():
    # 13 rows of 20 cells under 7 rows of 1 cell: 267 of 400 cells, below the threshold.
    # The row border 20 + 1502 * 0.01 differs from the written 35.02 in the last bit.
    base = box(-76.4, 34.89, -76.2, 35.02)
    stem = box(-76.4, 35.02, -76.39, 35.09)
    location = Location(geometry=shapely.union(base, stem), kind="polygon", digest="d")
    resolved = resolve_extent(None, region_on(location, None, _GRID), _GRID)
    assert resolved.fill == pytest.approx(267 / 400, abs=1e-12)
    assert resolved.choice is Extent.shape


@pytest.mark.parametrize(
    ("geometry", "share"),
    [
        (Point(-76.305, 36.905), 1.0),
        # two points in opposite corners of a 10 by 10 block of cells
        (MultiPoint([(-76.395, 36.805), (-76.305, 36.895)]), 2 / 100),
    ],
)
def test_points_with_a_distance_of_zero_touch_the_cells_that_hold_them(geometry, share):
    location = Location(geometry=geometry, kind="points", digest="d")
    region = region_on(location, {"distance": 0, "unit": "km"}, _GRID)
    assert resolve_extent(None, region, _GRID).fill == pytest.approx(share)


def test_edges_on_cell_borders_of_a_1_24_degree_grid_count_no_neighbouring_cell():
    # 1/24 degree borders are written to 9 decimals, as region_on rounds every coordinate.
    grid = Grid("EPSG:4326", (-130.0, -70.0), (20.0, 40.0), 1440, 480)

    def x(column):
        return round(-130 + column / 24, 9)

    def y(row):
        return round(20 + row / 24, 9)

    base = box(x(1273), y(348), x(1293), y(361))
    stem = box(x(1273), y(361), x(1274), y(368))
    location = Location(geometry=shapely.union(base, stem), kind="polygon", digest="d")
    resolved = resolve_extent(None, region_on(location, None, grid), grid)
    assert resolved.fill == pytest.approx(267 / 400, abs=1e-12)
    assert resolved.choice is Extent.shape


@pytest.mark.parametrize(
    "far_point",
    [(-76.30, 36.895), (-76.305, 36.90), (-76.30, 36.90)],
    ids=["column_border", "row_border", "corner"],
)
def test_a_point_on_the_far_border_of_the_rectangle_counts_a_cell(far_point):
    location = Location(geometry=MultiPoint([(-76.395, 36.805), far_point]), kind="points", digest="d")
    region = region_on(location, {"distance": 0, "unit": "km"}, _GRID)
    assert resolve_extent(None, region, _GRID).fill == pytest.approx(2 / 100)


@pytest.mark.parametrize(
    ("inside", "outside", "cells"),
    [
        ((-70.105, 36.805), (-69.995, 36.895), 11 * 10),
        ((-70.105, 39.895), (-70.005, 40.005), 11 * 11),
    ],
    ids=["beyond_the_last_column", "beyond_the_last_row"],
)
def test_a_point_beyond_the_grid_counts_no_cell(inside, outside, cells):
    location = Location(geometry=MultiPoint([inside, outside]), kind="points", digest="d")
    region = region_on(location, {"distance": 0, "unit": "km"}, _GRID)
    assert resolve_extent(None, region, _GRID).fill == pytest.approx(1 / cells)


@pytest.mark.parametrize(
    "points",
    [[(-76.30, 36.805), (-76.30, 36.895)], [(-76.395, 36.90), (-76.305, 36.90)]],
    ids=["one_column_border", "one_row_border"],
)
def test_points_along_one_cell_border_count_their_own_cells(points):
    # 2 points at the two ends of a line of 10 cells.
    location = Location(geometry=MultiPoint(points), kind="points", digest="d")
    region = region_on(location, {"distance": 0, "unit": "km"}, _GRID)
    assert resolve_extent(None, region, _GRID).fill == pytest.approx(2 / 10)
