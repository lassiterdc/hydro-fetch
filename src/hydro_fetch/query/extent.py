"""The three extents a project can state, the fill of a region, the extent it resolves to, and a margin.

The names are written here once so the model and the resolver read the same values.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import NamedTuple

import numpy as np
import shapely
from pyproj import CRS
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Region

__all__ = ["FILL_THRESHOLD", "Extent", "ResolvedExtent", "resolve_extent", "widen"]

FILL_THRESHOLD = 0.70

# A millionth of a cell, the package's border tolerance: a position that close to a cell border is on it.
_CELL_EPSILON = 1e-6
# Corners in a quarter of each rounded corner of a widened shape.
_QUARTER_SEGMENTS = 16


class Extent(StrEnum):
    """How much of the grid a request covers."""

    full_domain = "full_domain"
    rectangle = "rectangle"
    shape = "shape"


class ResolvedExtent(NamedTuple):
    """The geometry an extent resolves to, the extent chosen, and the fill of the region."""

    geometry: BaseGeometry
    choice: Extent
    fill: float


def resolve_extent(stated: Extent | str | None, region: Region | None, grid: Grid) -> ResolvedExtent:
    """Resolve a stated extent and a region on a grid into one geometry, the choice and the fill.

    A stated extent wins. Without one, a location of points gives the rectangle, and a polygon gives
    its shape when the fill of the region is below `FILL_THRESHOLD`. The full domain needs no region.
    """
    asked = _stated(stated)
    if asked is Extent.full_domain:
        return ResolvedExtent(box(grid.x[0], grid.y[0], grid.x[1], grid.y[1]), asked, 1.0)
    if region is None:
        raise ConfigurationError([Problem("extent", "a region is needed unless the extent is the full domain", asked)])
    fill = _fill(region, grid)
    if asked is not None:
        choice = asked
    elif region.kind == "points":
        choice = Extent.rectangle
    elif fill < FILL_THRESHOLD:
        choice = Extent.shape
    else:
        choice = Extent.rectangle
    geometry = region.geometry if choice is Extent.shape else box(*region.rectangle)
    return ResolvedExtent(geometry, choice, fill)


def widen(geometry: BaseGeometry, grid: Grid, cells: int) -> BaseGeometry:
    """Widen a geometry on a grid by a margin of cells, never less than the margin.

    A rectangle grows by `cells` whole cells on each side. A shape grows by at least the diagonal of
    `cells` by `cells` cells.
    """
    if cells == 0:
        return geometry
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    min_x, min_y, max_x, max_y = geometry.bounds
    if geometry.geom_type == "Polygon" and math.isclose(geometry.area, (max_x - min_x) * (max_y - min_y), rel_tol=1e-9):
        across, up = cells * cell_x, cells * cell_y
        return box(min_x - across, min_y - up, max_x + across, max_y + up)
    # The sides of a rounded corner are chords inside its circle: draw it around the true circle.
    distance = cells * math.hypot(cell_x, cell_y) / math.cos(math.pi / (4 * _QUARTER_SEGMENTS))
    return geometry.buffer(distance, quad_segs=_QUARTER_SEGMENTS)


def _stated(stated: Extent | str | None) -> Extent | None:
    if stated is None:
        return None
    if isinstance(stated, Extent):
        return stated
    try:
        return Extent(stated)
    except ValueError as error:
        raise ConfigurationError(
            [Problem("extent", "the extent must be the full domain, a rectangle or a shape", stated)]
        ) from error


def _fill(region: Region, grid: Grid) -> float:
    """The share of the grid cells of the rectangle that the region touches.

    On a grid in degrees, a buffer in degrees grows the four bounds into a rectangle already, so it has no
    cells to miss. A projected grid bends that box, so its cells are counted.
    """
    if region.buffer is not None and region.buffer.unit == "degrees" and CRS(grid.crs).is_geographic:
        return 1.0
    geometry = region.geometry
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    min_x, min_y, max_x, max_y = region.rectangle
    first_column, last_column = _cell_range(min_x, max_x, grid.x[0], cell_x, grid.nx)
    first_row, last_row = _cell_range(min_y, max_y, grid.y[0], cell_y, grid.ny)
    if geometry.area == 0.0:
        # Points on one cell border give a rectangle of no width: count the one cell that border belongs to.
        if first_column > last_column:
            first_column = last_column = min(first_column, grid.nx - 1)
        if first_row > last_row:
            first_row = last_row = min(first_row, grid.ny - 1)
    if first_column > last_column or first_row > last_row:
        return 1.0
    total = (last_column - first_column + 1) * (last_row - first_row + 1)
    if geometry.area == 0.0:
        return _point_fill(geometry, grid, cell_x, cell_y, first_column, last_column, first_row, last_row, total)
    rows = np.arange(first_row, last_row + 1)
    geometry_min_x, _, geometry_max_x, _ = geometry.bounds
    left = geometry_min_x - cell_x
    right = geometry_max_x + cell_x
    margin = _CELL_EPSILON * cell_y
    bottom = grid.y[0] + rows * cell_y + margin
    top = grid.y[0] + (rows + 1) * cell_y - margin
    corners = np.stack(
        [
            np.column_stack([np.full(len(rows), left), bottom]),
            np.column_stack([np.full(len(rows), left), top]),
            np.column_stack([np.full(len(rows), right), top]),
            np.column_stack([np.full(len(rows), right), bottom]),
            np.column_stack([np.full(len(rows), left), bottom]),
        ],
        axis=1,
    )
    strips = shapely.polygons(corners)
    cut = shapely.intersection(geometry, strips)
    parts, row_index = shapely.get_parts(cut, return_index=True)
    if len(parts) == 0:
        return 0.0
    keep = shapely.area(parts) > 0.0
    parts, row_index = parts[keep], row_index[keep]
    if len(parts) == 0:
        return 0.0
    bounds = shapely.bounds(parts)
    low = np.maximum(np.floor((bounds[:, 0] - grid.x[0]) / cell_x + _CELL_EPSILON).astype(int), first_column)
    high = np.minimum(np.ceil((bounds[:, 2] - grid.x[0]) / cell_x - _CELL_EPSILON).astype(int) - 1, last_column)
    keep = high >= low
    low, high, row_index = low[keep], high[keep], row_index[keep]
    if len(low) == 0:
        return 0.0
    order = np.lexsort((low, row_index))
    touched = 0
    current_row = -1
    last = first_column - 1
    for index, start, end in zip(row_index[order], low[order], high[order], strict=True):
        if index != current_row:
            current_row = index
            last = first_column - 1
        first = max(int(start), last + 1)
        if int(end) >= first:
            touched += int(end) - first + 1
            last = int(end)
    return touched / total


def _point_fill(
    geometry: BaseGeometry,
    grid: Grid,
    cell_x: float,
    cell_y: float,
    first_column: int,
    last_column: int,
    first_row: int,
    last_row: int,
    total: int,
) -> float:
    """The share of the rectangle's cells that hold a location of points of no area."""
    touched: set[tuple[int, int]] = set()
    for x, y in shapely.get_coordinates(geometry):
        across = (float(x) - grid.x[0]) / cell_x
        up = (float(y) - grid.y[0]) / cell_y
        column = math.floor(across + _CELL_EPSILON)
        row = math.floor(up + _CELL_EPSILON)
        if column == last_column + 1 and across - column <= _CELL_EPSILON:
            column = last_column
        if row == last_row + 1 and up - row <= _CELL_EPSILON:
            row = last_row
        if first_column <= column <= last_column and first_row <= row <= last_row:
            touched.add((column, row))
    return len(touched) / total


def _cell_range(low: float, high: float, origin: float, cell: float, count: int) -> tuple[int, int]:
    first = math.floor((low - origin) / cell + _CELL_EPSILON)
    last = math.ceil((high - origin) / cell - _CELL_EPSILON) - 1
    return max(first, 0), min(last, count - 1)
