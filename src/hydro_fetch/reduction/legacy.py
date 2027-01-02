"""The old rules that the current maps replace, each an option of the same decision.

`nearest_cell` takes for each feature the cell whose centre is nearest to the centre of its shape,
measured in a map projection. With `through` it takes the nearest centre of that dataset's grid
first, and then the nearest to that one, as the old script found the cells of one product by way
of those of another. `cell_mean` takes those cells for all areas of the file, counts each once and
gives every feature their mean. `pair_id` and `ledger_version` name the ledger rows of the
departure, and no value follows from them.

The candidates are the cells within two of the one that holds the point of the feature, or of the
cell at the edge of the grid that the point lies beyond; `query` refuses such a feature before. Of
cells at the same distance the first in the order of column and then row is taken.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import geopandas
import numpy as np
from pyproj import CRS
from shapely.geometry import MultiPolygon, Polygon

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.region import Features, feature_point
from hydro_fetch.reduction.apply import AGREE, CARRY, Map
from hydro_fetch.reduction.maps import build_map, shape_ground

__all__ = ["DUPLICATE_CELLS", "cell_mean", "nearest", "nearest_cell", "shares_a_cell"]

# The message of the old script, which stopped on it.
DUPLICATE_CELLS = "there are duplicate aorc values in a dataframe that should only have unique values"
_WITHIN = 2

# The column and the row of one cell for each feature.
Cells = tuple[np.ndarray, np.ndarray]


def _centres(grid: Grid, columns: np.ndarray, rows: np.ndarray, projection: Any) -> geopandas.GeoSeries:
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    points = geopandas.points_from_xy(grid.x[0] + (columns + 0.5) * cell_x, grid.y[0] + (rows + 0.5) * cell_y)
    return geopandas.GeoSeries(points, crs=grid.crs).to_crs(projection)


def _index(values: np.ndarray, edges: tuple[float, float], count: int) -> np.ndarray:
    """Return the cell of one axis that holds each value, or the one at the edge it lies beyond."""
    at = np.floor((values - edges[0]) / (edges[1] - edges[0]) * count)
    return np.clip(at, 0, count - 1).astype(np.int64)


def _take(points: geopandas.GeoSeries, degrees: Sequence[Any], grid: Grid, projection: Any) -> Cells:
    """Return for each point in `projection` the cell of the grid whose centre is nearest to it.

    `degrees` holds the point of each feature, around whose cell the candidates lie.
    """
    held = geopandas.GeoSeries(list(degrees), crs="EPSG:4326").to_crs(grid.crs)
    x, y = held.x.to_numpy(), held.y.to_numpy()
    if CRS.from_user_input(grid.crs).is_geographic:
        middle = (grid.x[0] + grid.x[1]) / 2
        x = middle + (x - middle + 180.0) % 360.0 - 180.0
    cells = np.column_stack([_index(x, grid.x, grid.nx), _index(y, grid.y, grid.ny)])
    offsets = np.arange(-_WITHIN, _WITHIN + 1)
    columns = np.clip(cells[:, 0, None] + offsets, 0, grid.nx - 1)
    rows = np.clip(cells[:, 1, None] + offsets, 0, grid.ny - 1)
    # Each candidate once, in the order of column and then row.
    found = np.unique(columns[:, :, None] * grid.ny + rows[:, None, :])
    column, row = np.divmod(found, grid.ny)
    joined = geopandas.sjoin_nearest(
        geopandas.GeoDataFrame(geometry=points.values, crs=points.crs),
        geopandas.GeoDataFrame(geometry=_centres(grid, column, row, projection).values, crs=points.crs),
        how="left",
    )
    first = joined["index_right"].groupby(level=0).min().sort_index().to_numpy()
    return column[first], row[first]


def nearest(
    shapes: Sequence[Any],
    crs: Any,
    grid: Grid,
    *,
    projection: str,
    through: Grid | None = None,
) -> tuple[Cells, Cells | None]:
    """Return the nearest cell of `grid` for each shape, and the cell of `through` it went by."""
    projection = CRS.from_user_input(projection)
    points = geopandas.GeoSeries(list(shapes), crs=crs).to_crs(projection).centroid
    degrees = [feature_point(shape, crs) for shape in shapes]
    if through is None:
        return _take(points, degrees, grid, projection), None
    first = _take(points, degrees, through, projection)
    return _take(_centres(through, *first, projection), degrees, grid, projection), first


def shares_a_cell(first: Cells, second: Cells) -> bool:
    """Tell whether two different cells of `first` went to one cell of `second`."""

    def count(cells: Cells) -> int:
        return len(set(zip(cells[0].tolist(), cells[1].tolist(), strict=True)))

    return count(second) < count(first)


def _cells(features: Features, grid: Grid, crs: Any, projection: str, through: str) -> Cells:
    other = None if through == "none" else load_registry().datasets[through].grid
    cells, first = nearest(features.shapes, crs, grid, projection=projection, through=other)
    if first is not None and shares_a_cell(first, cells):
        raise ConfigurationError([Problem("through", DUPLICATE_CELLS, through)])
    return cells


def _grounds(features: Features, grid: Grid, crs: Any) -> list[float | None]:
    problems: list[Problem] = []
    areas = [
        shape_ground(shape, crs, grid, f"features.feature[{name}]", problems)
        for name, shape in zip(features.names, features.shapes, strict=True)
    ]
    if problems:
        raise ConfigurationError(problems)
    return areas


def _points(features: Features, crs: Any) -> list[tuple[float, float]]:
    found = [feature_point(shape, crs) for shape in features.shapes]
    return [(point.x, point.y) for point in found]


def nearest_cell(
    features: Features, grid: Grid, *, projection: str, through: str, crs: Any = "EPSG:4326", **settings: Any
) -> Map:
    """Take for each feature the cell whose centre is nearest in `projection`."""
    columns, rows = _cells(features, grid, crs, projection, through)
    count = len(features.names)
    return build_map(
        features.names,
        _points(features, crs),
        _grounds(features, grid, crs),
        [1.0] * count,
        grid,
        np.arange(count),
        columns,
        rows,
        np.ones(count),
        np.ones(count, dtype=bool),
        CARRY,
    )


def cell_mean(
    features: Features, grid: Grid, *, projection: str, through: str, crs: Any = "EPSG:4326", **settings: Any
) -> Map:
    """Give every area the mean of the cells nearest to all areas, each cell counted once."""
    problems = [
        Problem(f"features.feature[{name}]", "the shape has no area", shape.geom_type)
        for name, shape in zip(features.names, features.shapes, strict=True)
        if not isinstance(shape, Polygon | MultiPolygon)
    ]
    if problems:
        raise ConfigurationError(problems)
    columns, rows = _cells(features, grid, crs, projection, through)
    # By row and then column, the order of the entries of a map.
    row, column = np.divmod(np.unique(rows * grid.nx + columns), grid.nx)
    count, cells = len(features.names), row.size
    return build_map(
        features.names,
        _points(features, crs),
        _grounds(features, grid, crs),
        [float(cells)] * count,
        grid,
        np.repeat(np.arange(count), cells),
        np.tile(column, count),
        np.tile(row, count),
        np.ones(count * cells),
        np.ones(count * cells, dtype=bool),
        AGREE,
    )
