"""A geometry carried to another grid, and widened by a margin of cells."""

from __future__ import annotations

import subprocess
import sys

import numpy as np
import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ProcessingError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.extent import widen
from hydro_fetch.query.region import carry

_DEGREES = Grid("EPSG:4326", (-100.0, -60.0), (20.0, 50.0), 400, 300)
_UTM = Grid("EPSG:32618", (0.0, 1_000_000.0), (3_600_000.0, 4_600_000.0), 1000, 1000)
_ALBERS = Grid("EPSG:5070", (1_000_000.0, 2_200_000.0), (1_200_000.0, 2_400_000.0), 1200, 1200)


def _corners_and_edges(geometry: BaseGeometry) -> np.ndarray:
    return shapely.get_coordinates(shapely.segmentize(geometry, geometry.length / 5000.0))


@pytest.mark.parametrize(
    ("geometry", "crs", "grid"),
    [
        (box(-78.0, 34.0, -73.0, 39.0), "EPSG:4326", _UTM),
        (box(200_000.0, 3_800_000.0, 600_000.0, 4_300_000.0), "EPSG:32618", _DEGREES),
        (box(200_000.0, 3_800_000.0, 600_000.0, 4_300_000.0), "EPSG:32618", _ALBERS),
    ],
    ids=["degrees-to-projected", "projected-to-degrees", "projected-to-projected"],
)
def test_a_carried_region_holds_the_original(geometry: Polygon, crs: str, grid: Grid):
    carried = carry(geometry, crs, grid)

    transformer = Transformer.from_crs(crs, grid.crs, always_xy=True)
    edges = _corners_and_edges(geometry)
    x, y = transformer.transform(edges[:, 0], edges[:, 1])
    assert shapely.intersects_xy(carried.buffer(1e-9), x, y).all()


def test_a_geometry_on_the_same_projected_grid_is_left_as_it_is():
    region = box(200_000.0, 3_800_000.0, 201_000.0, 3_801_000.0)
    assert carry(region, "EPSG:32618", _UTM) == region


def test_longitudes_move_by_whole_turns_onto_a_degree_grid():
    grid = Grid("EPSG:4326", (260.0, 300.0), (20.0, 50.0), 400, 300)
    assert carry(box(-80.0, 30.0, -79.0, 31.0), "EPSG:4326", grid) == box(280.0, 30.0, 281.0, 31.0)


@pytest.mark.parametrize(
    ("geometry", "crs", "grid"),
    [
        (box(10.0, 30.0, 11.0, 31.0), "EPSG:4326", _DEGREES),
        (box(10.0, 30.0, 11.0, 31.0), "EPSG:4326", _UTM),
        (box(5_000_000.0, 3_800_000.0, 5_001_000.0, 3_801_000.0), "EPSG:32618", _UTM),
    ],
)
def test_a_geometry_wholly_outside_the_grid_is_a_processing_error(geometry: Polygon, crs: str, grid: Grid):
    with pytest.raises(ProcessingError):
        carry(geometry, crs, grid)


def test_a_rectangle_grows_by_whole_cells_on_each_side():
    rectangle = box(-78.03, 34.05, -77.01, 35.0)
    assert widen(rectangle, _DEGREES, 2).equals_exact(box(-78.23, 33.85, -76.81, 35.2), 1e-9)
    assert widen(rectangle, _DEGREES, 0) is rectangle


@pytest.mark.parametrize(
    "shape",
    [
        Polygon([(-78.0, 34.0), (-77.0, 34.0), (-78.0, 35.0)]),
        Point(-77.55, 34.45).buffer(0.2),
        Point(-77.55, 34.45),
    ],
    ids=["triangle", "circle", "point"],
)
def test_a_widened_shape_holds_every_cell_within_the_margin(shape: BaseGeometry):
    cells = 3
    columns, rows = np.meshgrid(np.arange(200, 250), np.arange(120, 170))
    columns, rows = columns.ravel(), rows.ravel()
    boxes = shapely.box(-100 + columns * 0.1, 20 + rows * 0.1, -99.9 + columns * 0.1, 20.1 + rows * 0.1)
    touched = shapely.intersects(shape, boxes.astype(object))
    near = (
        (np.abs(columns[:, None] - columns[touched][None, :]) <= cells)
        & (np.abs(rows[:, None] - rows[touched][None, :]) <= cells)
    ).any(axis=1)

    widened = widen(shape, _DEGREES, cells)

    assert shapely.intersects(widened, boxes[near]).all()
    assert widened.buffer(1e-9).covers(shape.buffer(cells * np.hypot(0.1, 0.1)))


def test_the_region_and_extent_modules_load_without_pydantic():
    code = "import sys; sys.modules['pydantic'] = None; import hydro_fetch.query.region, hydro_fetch.query.extent"
    subprocess.run([sys.executable, "-c", code], check=True)
