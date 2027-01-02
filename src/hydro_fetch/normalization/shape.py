"""The cut to a shape: every cell the shape shares ground with, and no other."""

from __future__ import annotations

from typing import Any

import numpy as np
import rioxarray  # noqa: F401  # registers the .rio accessor
import shapely
import xarray as xr
from affine import Affine
from rioxarray.exceptions import NoDataInBounds
from shapely.geometry import shape

from hydro_fetch.acquisition.input import cell_bounds
from hydro_fetch.failures import ProcessingError
from hydro_fetch.product.grid import Grid

__all__ = ["keep_touched"]


def _places(centres: np.ndarray, edges: tuple[float, float], count: int) -> np.ndarray:
    """Return the place of each centre on an axis of a grid, counted from its low edge."""
    return np.rint((centres - edges[0]) / (edges[1] - edges[0]) * count - 0.5).astype(np.int64)


def _candidates(geometry: Any, columns: np.ndarray, rows: np.ndarray, grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Return the row and column index in the window of each cell near the outline of `geometry`."""
    width, height = (grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny
    points = shapely.get_coordinates(shapely.segmentize(geometry, min(width, height) / 2))
    # The window counts its columns from the west and its rows from the north.
    column = np.floor((points[:, 0] - grid.x[0]) / width).astype(np.int64) - columns[0]
    row = rows[0] - np.floor((points[:, 1] - grid.y[0]) / height).astype(np.int64)
    around = np.arange(-1, 2)
    column = (column[:, None, None] + around[None, None, :]).repeat(3, axis=1).ravel()
    row = (row[:, None, None] + around[None, :, None]).repeat(3, axis=2).ravel()
    near = (column >= 0) & (column < columns.size) & (row >= 0) & (row < rows.size)
    return np.divmod(np.unique(row[near] * columns.size + column[near]), columns.size)


def _marked(geometry: Any, values: xr.DataArray, grid: Grid) -> np.ndarray:
    """Return which cells of the window, on `latitude, longitude`, share ground with `geometry`."""
    columns = _places(values["longitude"].values, grid.x, grid.nx)
    rows = _places(values["latitude"].values, grid.y, grid.ny)
    west = np.empty(columns.size)
    east = np.empty(columns.size)
    for index, column in enumerate(columns.tolist()):
        west[index], _, east[index], _ = cell_bounds(grid, (column, column), (0, 0))
    south = np.empty(rows.size)
    north = np.empty(rows.size)
    for index, row in enumerate(rows.tolist()):
        _, south[index], _, north[index] = cell_bounds(grid, (0, 0), (row, row))
    plane = xr.DataArray(
        np.ones((rows.size, columns.size), dtype=np.float32),
        coords={"latitude": values["latitude"].values, "longitude": values["longitude"].values},
        dims=("latitude", "longitude"),
    )
    plane = plane.rio.set_spatial_dims(x_dim="longitude", y_dim="latitude").rio.write_crs(grid.crs)
    # Stated from the edges, so that a window of one row or column has a transform too.
    width, height = (grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny
    plane = plane.rio.write_transform(Affine(width, 0, west[0], 0, -height, north[0])).rio.write_nodata(np.nan)
    try:
        marked = np.asarray(plane.rio.clip([geometry], all_touched=True, drop=False).values) == 1
    except NoDataInBounds:
        marked = np.zeros(plane.shape, dtype=bool)
    # Every cell the outline meets is decided exactly; the library decides the others alone.
    row, column = _candidates(geometry, columns, rows, grid)
    boxes = shapely.box(west[column], south[row], east[column], north[row])
    shapely.prepare(geometry)
    marked[row, column] = shapely.intersects(geometry, boxes) & ~shapely.touches(geometry, boxes)
    return marked


def keep_touched(values: xr.DataArray, geometry: Any, grid: Grid) -> xr.DataArray:
    """Return `values` with missing values in every cell that shares no ground with `geometry`.

    A cell that only shares an edge or a corner is left out. No value is read.

    Args:
        values: 32-bit numbers on `latitude, longitude` and other dimensions: cells of `grid`, rows
            from north to south and columns from west to east.
        geometry: A shape in the coordinates of the grid, as `shapely` or GeoJSON.
        grid: The registered grid the cells are part of.

    Raises:
        ProcessingError: The shape touches no cell.
    """
    geometry = shape(geometry)
    marked = _marked(geometry, values, grid)
    if not marked.any():
        raise ProcessingError(f"the shape with the bounds {geometry.bounds} touches no cell of the grid")
    return values.where(xr.DataArray(marked, dims=("latitude", "longitude")))
