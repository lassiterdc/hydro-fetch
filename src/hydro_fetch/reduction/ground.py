"""Ground area that a shape and each cell of a grid have in common, on the WGS84 ellipsoid.

The shape is put on the grid by `query.region.placed_on_grid` and cut with the rectangles of the
cells. On a grid in degrees a piece is measured in the plane of longitude in radians and the
function of latitude that keeps areas, which is the formula of EPSG:6933 without its cut at 180
degrees. A piece of a grid in a map projection goes back to degrees first; one near a pole is
measured in the polar projection that keeps areas instead.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

import numpy as np
import shapely
from pyproj import CRS, Transformer
from shapely.geometry.base import BaseGeometry

from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import cells_of_placed, degrees_with_corners, placed_on_grid

__all__ = ["Ground", "ground", "whole_ground"]

# The WGS84 ellipsoid.
_RADIUS = 6_378_137.0
_FLATTENING = 1.0 / 298.257223563
_ECCENTRICITY = (_FLATTENING * (2.0 - _FLATTENING)) ** 0.5
# From this latitude on a piece of a projected grid is measured in a polar projection.
_POLAR_LATITUDE = 80.0
_POLAR_CRS = {True: "EPSG:6931", False: "EPSG:6932"}
# A cell counts as wholly inside a shape when the piece lacks less of it than this share.
_INSIDE_TOLERANCE = 1e-9


@dataclass(frozen=True)
class Ground:
    """The ground a shape shares with the cells of a grid, in square metres.

    The cells are in the order of their rows and then their columns. `parts` is the ground of the
    piece of each cell, `cells` that of each whole cell, and `whole` that of the whole shape, the
    part beyond the grid included. `inside` says whether a cell lies wholly in the shape.
    """

    columns: np.ndarray
    rows: np.ndarray
    parts: np.ndarray
    cells: np.ndarray
    inside: np.ndarray
    whole: float


def ground(shape: BaseGeometry, crs: Any, grid: Grid) -> Ground:
    """Return the ground a shape given in `crs` shares with each cell of the grid."""
    placed = placed_on_grid(shape, crs, grid)
    columns, rows = cells_of_placed(placed, grid)
    target = CRS.from_user_input(grid.crs)
    step = _step(grid, target)
    boxes = _boxes(grid, columns, rows)
    cell_areas = _measure(boxes, target, step)
    parts = np.zeros(columns.size)
    for part in placed:
        parts += _piece_areas(part, boxes, rows, cell_areas, target, step)
    inside = parts >= cell_areas * (1.0 - _INSIDE_TOLERANCE)
    return Ground(columns, rows, parts, cell_areas, inside, _whole(shape, crs, grid, placed, target, step))


def whole_ground(shape: BaseGeometry, crs: Any, grid: Grid) -> float:
    """Return the ground of a whole shape given in `crs`, as `ground` gives it for this grid."""
    target = CRS.from_user_input(grid.crs)
    step = _step(grid, target)
    placed = placed_on_grid(shape, crs, grid) if step is not None else ()
    return _whole(shape, crs, grid, placed, target, step)


def _step(grid: Grid, crs: CRS) -> float | None:
    """Return the longest edge between two corners of a piece that is turned back into degrees."""
    if crs.is_geographic:
        return None
    return min((grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny) / 10.0


def _whole(
    shape: BaseGeometry,
    crs: Any,
    grid: Grid,
    placed: Sequence[BaseGeometry],
    target: CRS,
    step: float | None,
) -> float:
    if target.is_geographic:
        # The same shape at every turn of longitude, so it is measured once, off the grid too.
        placed = (degrees_with_corners(shape, crs, grid),)
    return float(_measure(np.array(placed, dtype=object), target, step).sum())


def _boxes(grid: Grid, columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    return shapely.box(
        grid.x[0] + columns * cell_x,
        grid.y[0] + rows * cell_y,
        grid.x[0] + (columns + 1) * cell_x,
        grid.y[0] + (rows + 1) * cell_y,
    )


def _piece_areas(
    part: BaseGeometry,
    boxes: np.ndarray,
    rows: np.ndarray,
    cell_areas: np.ndarray,
    crs: CRS,
    step: float | None,
) -> np.ndarray:
    """Return the ground of the piece of one part in each box. A box wholly inside is not cut."""
    shapely.prepare(part)
    covered = shapely.covers(part, boxes)
    areas = np.where(covered, cell_areas, 0.0)
    cut = np.flatnonzero(~covered & shapely.intersects(part, boxes))
    if not cut.size:
        return areas
    pieces = np.empty(cut.size, dtype=object)
    # Each row of cells is cut from a strip of the part, so a long outline is not walked for every cell.
    for row in np.unique(rows[cut]):
        members = rows[cut] == row
        bounds = shapely.bounds(boxes[cut[members]])
        strip = shapely.intersection(
            part, shapely.box(bounds[:, 0].min(), bounds[0, 1], bounds[:, 2].max(), bounds[0, 3])
        )
        pieces[members] = shapely.intersection(strip, boxes[cut[members]])
    areas[cut] = _measure(pieces, crs, step)
    return areas


def _authalic(latitudes: np.ndarray) -> np.ndarray:
    """Return the ordinate of the cylindrical equal-area plane of the ellipsoid for latitudes in degrees."""
    sine = np.sin(np.radians(latitudes))
    term = _ECCENTRICITY * sine
    q = (1.0 - _ECCENTRICITY**2) * (sine / (1.0 - term**2) + np.arctanh(term) / _ECCENTRICITY)
    return _RADIUS * q / 2.0


@cache
def _transformer(source: str, target: str) -> Transformer:
    return Transformer.from_crs(source, target, always_xy=True)


def _measure(geometries: np.ndarray, crs: CRS, step: float | None) -> np.ndarray:
    """Return the ground of each geometry in `crs`; lines and points have none."""
    count = len(geometries)
    if step is not None:
        geometries = shapely.segmentize(geometries, step)
    parts, part_of = shapely.get_parts(geometries, return_index=True)
    # A cut can give a collection that holds a multipolygon.
    parts, inner = shapely.get_parts(parts, return_index=True)
    part_of = part_of[inner]
    polygons = shapely.get_type_id(parts) == shapely.GeometryType.POLYGON
    parts, part_of = parts[polygons], part_of[polygons]
    rings, polygon_of = shapely.get_rings(parts, return_index=True)
    if not rings.size:
        return np.zeros(count)
    coords, ring_of = shapely.get_coordinates(rings, return_index=True)
    starts = np.flatnonzero(np.r_[True, ring_of[1:] != ring_of[:-1]])
    geometry_of_ring = part_of[polygon_of]
    geometry_of = geometry_of_ring[ring_of]
    x, y = coords[:, 0], coords[:, 1]
    if crs.is_geographic:
        x, y = _RADIUS * np.radians(x), _authalic(y)
    else:
        lon, lat = _transformer(crs.to_wkt(), "EPSG:4326").transform(x, y)
        lon, lat = np.asarray(lon), np.asarray(lat)
        # Longitudes counted on along each ring without a jump at 180 degrees.
        turns = np.r_[0.0, -360.0 * np.round(np.diff(lon) / 360.0)]
        turns[starts] = 0.0
        turns = np.cumsum(turns)
        unwrapped = lon + turns - turns[starts][ring_of]
        ends = np.r_[starts[1:], len(ring_of)] - 1
        # A ring that does not close in longitude goes around a pole.
        around = np.zeros(count, dtype=bool)
        around[geometry_of_ring[np.abs(unwrapped[ends] - unwrapped[starts]) > 180.0]] = True
        near = around.copy()
        near[geometry_of[np.abs(lat) >= _POLAR_LATITUDE]] = True
        x, y = _RADIUS * np.radians(unwrapped), _authalic(lat)
        latitude_sum = np.bincount(geometry_of, weights=lat, minlength=count)
        for north in (True, False):
            polar = near[geometry_of] & ((latitude_sum[geometry_of] >= 0.0) == north)
            if polar.any():
                x[polar], y[polar] = _transformer("EPSG:4326", _POLAR_CRS[north]).transform(lon[polar], lat[polar])
    x = x - x[starts][ring_of]
    y = y - y[starts][ring_of]
    same = ring_of[1:] == ring_of[:-1]
    cross = (x[:-1] * y[1:] - x[1:] * y[:-1])[same]
    ring_areas = 0.5 * np.abs(np.bincount(ring_of[:-1][same], weights=cross, minlength=rings.size))
    # The first ring of a polygon is its outline, the others are holes.
    outline = np.r_[True, polygon_of[1:] != polygon_of[:-1]]
    return np.bincount(geometry_of_ring, weights=np.where(outline, ring_areas, -ring_areas), minlength=count)
