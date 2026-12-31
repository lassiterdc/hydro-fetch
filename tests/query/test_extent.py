"""The fill of a region and the extent it resolves to."""

from __future__ import annotations

import math
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.extent import FILL_THRESHOLD, Extent, resolve_extent
from hydro_fetch.query.region import Location, Region, location_from, region_on

_AUTHOR_GRID_X = (-130.0, -70.0)
_AUTHOR_GRID_Y = (20.0, 40.0)


def _grid(cell: float, x: tuple[float, float] = _AUTHOR_GRID_X, y: tuple[float, float] = _AUTHOR_GRID_Y) -> Grid:
    nx = round((x[1] - x[0]) / cell)
    ny = round((y[1] - y[0]) / cell)
    return Grid("EPSG:4326", x, y, nx, ny)


def _author_shape(scale: float = 1.0) -> BaseGeometry:
    rng = np.random.default_rng(0)
    angles = np.linspace(0, 2 * np.pi, 400, endpoint=False)
    radii = 0.3 * (1 + 0.35 * np.sin(3 * angles) + 0.1 * rng.standard_normal(400))
    shape: BaseGeometry = Polygon(np.c_[radii * np.cos(angles), radii * np.sin(angles)]).buffer(0)
    if not isinstance(shape, Polygon):
        shape = max(shapely.get_parts(shape), key=lambda part: part.area)
    shape = shapely.affinity.scale(shape, xfact=scale, yfact=scale, origin=(0.0, 0.0))
    return shapely.affinity.translate(shape, xoff=-76.3, yoff=36.9)


def _region(geometry: BaseGeometry, grid: Grid, kind: str = "polygon", buffer: Any = None) -> Region:
    location = Location(geometry=geometry, kind=kind, digest="d")
    return region_on(location, buffer, grid)


def _every_cell_share(region: Region, grid: Grid) -> float:
    """Count with a test of every cell of the rectangle: a border-only contact does not touch."""
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    min_x, min_y, max_x, max_y = region.rectangle
    first_column = max(math.floor((min_x - grid.x[0]) / cell_x + 1e-9), 0)
    last_column = min(math.ceil((max_x - grid.x[0]) / cell_x - 1e-9) - 1, grid.nx - 1)
    first_row = max(math.floor((min_y - grid.y[0]) / cell_y + 1e-9), 0)
    last_row = min(math.ceil((max_y - grid.y[0]) / cell_y - 1e-9) - 1, grid.ny - 1)
    rows, columns = np.meshgrid(
        np.arange(first_row, last_row + 1), np.arange(first_column, last_column + 1), indexing="ij"
    )
    cells = shapely.box(
        grid.x[0] + columns * cell_x,
        grid.y[0] + rows * cell_y,
        grid.x[0] + (columns + 1) * cell_x,
        grid.y[0] + (rows + 1) * cell_y,
    )
    touched = shapely.area(shapely.intersection(region.geometry, cells)) > 0.0
    return float(touched.mean())


def test_the_fill_on_two_grids_equals_a_test_of_every_cell():
    shape = _author_shape()
    for cell in (0.01, 1 / 24):
        grid = _grid(cell)
        region = _region(shape, grid)
        geometry, choice, fill = resolve_extent(None, region, grid)
        assert fill == pytest.approx(_every_cell_share(region, grid), abs=1e-12)
        assert geometry is not None and choice in (Extent.shape, Extent.rectangle)


def test_the_author_shape_fills_0_5701_on_0_01_and_0_6474_on_1_24():
    shape = _author_shape()
    fills = {}
    for cell in (0.01, 1 / 24):
        grid = _grid(cell)
        region = _region(shape, grid)
        fills[cell] = resolve_extent(None, region, grid).fill
    assert fills[0.01] == pytest.approx(0.5701, abs=5e-5)
    assert fills[1 / 24] == pytest.approx(0.6474, abs=5e-5)


def test_the_choice_falls_on_each_side_of_the_threshold_and_differs_between_two_grids():
    shape = _author_shape(scale=0.2)
    fine_grid = _grid(0.01)
    fine_region = _region(shape, fine_grid)
    fine_geometry, fine_choice, fine_fill = resolve_extent(None, fine_region, fine_grid)
    assert fine_fill < FILL_THRESHOLD
    assert fine_choice is Extent.shape
    assert fine_geometry == fine_region.geometry

    coarse_grid = _grid(1 / 24)
    coarse_region = _region(shape, coarse_grid)
    coarse_geometry, coarse_choice, coarse_fill = resolve_extent(None, coarse_region, coarse_grid)
    assert coarse_fill >= FILL_THRESHOLD
    assert coarse_choice is Extent.rectangle
    assert coarse_geometry == box(*coarse_region.rectangle)


def test_a_cell_that_shares_only_a_border_does_not_count():
    grid = _grid(1.0, x=(0.0, 10.0), y=(0.0, 10.0))
    corner_missing = shapely.union(box(0, 0, 2, 1), box(0, 1, 1, 2))
    region = _region(corner_missing, grid)
    _, choice, fill = resolve_extent(None, region, grid)
    assert fill == pytest.approx(3 / 4)
    assert choice is Extent.rectangle

    diagonal = MultiPolygon([box(0, 0, 1, 1), box(1, 1, 2, 2), box(2, 2, 3, 3)])
    region = _region(diagonal, grid)
    _, choice, fill = resolve_extent(None, region, grid)
    assert fill == pytest.approx(3 / 9)
    assert choice is Extent.shape


def test_a_polygon_smaller_than_a_cell_touches_one_cell():
    grid = _grid(1.0, x=(0.0, 10.0), y=(0.0, 10.0))
    region = _region(box(1.2, 1.2, 1.7, 1.7), grid)
    geometry, choice, fill = resolve_extent(None, region, grid)
    assert fill == 1.0
    assert choice is Extent.rectangle
    assert geometry == box(*region.rectangle)
    assert _every_cell_share(region, grid) == 1.0


def test_a_stated_extent_wins():
    grid = _grid(0.01)
    below = _region(_author_shape(scale=0.2), grid)
    _, choice, _ = resolve_extent(None, below, grid)
    assert choice is Extent.shape

    geometry, choice, fill = resolve_extent(Extent.rectangle, below, grid)
    assert choice is Extent.rectangle
    assert geometry == box(*below.rectangle)
    assert fill < FILL_THRESHOLD

    above = _region(_author_shape(scale=0.2), _grid(1 / 24))
    coarse_grid = _grid(1 / 24)
    _, choice, _ = resolve_extent(None, above, coarse_grid)
    assert choice is Extent.rectangle

    geometry, choice, _ = resolve_extent(Extent.shape, above, coarse_grid)
    assert choice is Extent.shape
    assert geometry == above.geometry

    geometry, choice, fill = resolve_extent(Extent.full_domain, below, grid)
    assert choice is Extent.full_domain
    assert geometry == box(grid.x[0], grid.y[0], grid.x[1], grid.y[1])
    assert fill == 1.0


def test_the_full_domain_needs_no_region():
    grid = _grid(0.01)
    geometry, choice, fill = resolve_extent(Extent.full_domain, None, grid)
    assert choice is Extent.full_domain
    assert geometry == box(grid.x[0], grid.y[0], grid.x[1], grid.y[1])
    assert fill == 1.0
    for stated in (Extent.rectangle, Extent.shape, None):
        with pytest.raises(ConfigurationError):
            resolve_extent(stated, None, grid)


def test_points_give_the_rectangle():
    grid = _grid(1.0, x=(0.0, 10.0), y=(0.0, 10.0))
    point = Point(5.5, 5.5)
    for buffer in ({"distance": 0.2, "unit": "degrees"}, {"distance": 10.0, "unit": "km"}):
        region = _region(point, grid, kind="points", buffer=buffer)
        geometry, choice, fill = resolve_extent(None, region, grid)
        assert choice is Extent.rectangle
        assert geometry == box(*region.rectangle)
        assert 0.0 <= fill <= 1.0


def test_a_polygon_with_a_degree_buffer_is_a_rectangle_with_fill_1():
    grid = _grid(0.01)
    region = _region(_author_shape(), grid, buffer={"distance": 0.1, "unit": "degrees"})
    assert region.geometry == box(*region.rectangle)
    geometry, choice, fill = resolve_extent(None, region, grid)
    assert fill == 1.0
    assert choice is Extent.rectangle
    assert geometry == region.geometry


def test_a_degree_buffer_has_fill_one_on_a_degree_grid_alone():
    triangle = gpd.GeoDataFrame(geometry=[Polygon([(-100, 30), (-70, 30), (-100, 48)])], crs="EPSG:4326")
    location = location_from(triangle, "polygon", "0" * 64)
    buffer = {"distance": 0.1, "unit": "degrees"}
    degrees = Grid("EPSG:4326", x=(-130.0, -60.0), y=(20.0, 55.0), nx=700, ny=350)
    projected = Grid("EPSG:5070", x=(-2500000.0, 2500000.0), y=(200000.0, 3400000.0), nx=500, ny=320)

    assert resolve_extent(None, region_on(location, buffer, degrees), degrees).fill == 1.0
    assert resolve_extent(None, region_on(location, buffer, projected), projected).fill < 1.0
