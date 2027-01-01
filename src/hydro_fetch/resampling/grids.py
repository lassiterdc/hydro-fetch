"""Average, nearest and bilinear from one grid to another, each one option of `spatial_method`.

The work is cut into blocks of input cells that are counted on the declared input grid from its
top and left. A target cell belongs to the block of the first input cell it touches. The windows
and transforms of a block come from the two declared grids alone, so a value has the same bits
whatever part of either product a request holds or wants; the cut to the wanted cells comes last.

Along each axis positions are counted in input cells from the left or top edge of the input grid.
The share of area of a target cell is the overlap with the input cells that count, worked out
along rows and columns and multiplied. An input cell covered in part counts with its measured
area where it lies whole in one target cell or may be divided.

The result is lazy. Each time slice of each block of cells is its own call of `rioxarray`; one
task of the graph holds the calls of one block over one run of time steps.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby

import dask.array as da
import numpy as np
import rioxarray  # noqa: F401  (registers the `rio` accessor)
import xarray as xr
from pyproj import CRS
from rasterio.crs import CRS as RasterCRS  # noqa: N811
from rasterio.enums import Resampling
from rasterio.transform import Affine

from hydro_fetch.markers import replaces
from hydro_fetch.product.grid import Grid
from hydro_fetch.resampling.share import TOLERANCE, ResamplingError, Sampled, divisible

__all__ = ["Window", "average", "bilinear", "nearest", "same_crs"]

# An overlap or a distance below this part of an input cell is none.
_TOUCH = 1e-6


@dataclass(frozen=True)
class Window:
    """The target of a spatial method: a declared grid and the cells of it that are wanted.

    `x` and `y` are the coordinates of the wanted cell centres. None means every cell of the
    grid, with `y` in the order the input has.
    """

    grid: Grid
    x: np.ndarray | None = None
    y: np.ndarray | None = None


def same_crs(first: str, second: str) -> bool:
    """Whether two texts state one coordinate system."""
    return first == second or CRS.from_user_input(first).equals(CRS.from_user_input(second))


@dataclass(frozen=True)
class _Line:
    """One axis: the input cells 0 to `cells` and the target cells on the same line."""

    cells: int
    start: float  # lower edge of target cell 0, in input cells
    width: float  # width of a target cell, in input cells
    targets: int

    def touched(self) -> tuple[np.ndarray, np.ndarray]:
        """Return for each target cell the first input cell it touches and the one after the last.

        A cell that shares no ground with the input has a stop that is not above its first.
        """
        low = self.start + self.width * np.arange(self.targets)
        first = np.maximum(np.floor(low + _TOUCH), 0).astype("int64")
        stop = np.minimum(np.ceil(low + self.width - _TOUCH), self.cells).astype("int64")
        overlap = np.minimum(low + self.width, self.cells) - np.maximum(low, 0)
        return first, np.where(overlap > _TOUCH, stop, first)

    def window(self, low: int, high: int, extra: int) -> tuple[int, int]:
        """Return the input cells that the target cells `low` to `high` reach, with `extra` on each side.

        The window goes beyond the input where a target cell does. Those cells hold nothing, and
        `average` weighs a cell at the edge of the input wrongly without them.
        """
        first = int(np.floor(self.start + self.width * low + _TOUCH))
        stop = int(np.ceil(self.start + self.width * high - _TOUCH))
        return first - extra, stop + extra

    def weights(self, cells: tuple[int, int], targets: tuple[int, int]) -> np.ndarray:
        """Return the part of each target cell that each input cell covers, as (target, input)."""
        low = self.start + self.width * np.arange(*targets)[:, None]
        edge = np.arange(*cells)[None, :]
        overlap = np.minimum(low + self.width, edge + 1) - np.maximum(low, edge)
        return np.where(overlap > _TOUCH, overlap, 0.0) / self.width

    def whole(self, cells: tuple[int, int]) -> np.ndarray:
        """Return for each input cell whether no edge of a target cell cuts it."""
        edges = self.start + self.width * np.arange(self.targets + 1)
        index = np.floor(edges)
        inside = edges - index
        cut = index[(inside > _TOUCH) & (inside < 1 - _TOUCH)].astype("int64") - cells[0]
        out = np.ones(cells[1] - cells[0], dtype=bool)
        out[cut[(cut >= 0) & (cut < out.size)]] = False
        return out


@dataclass(frozen=True)
class _Part:
    """One block along one axis."""

    window: tuple[int, int]  # the input cells read
    targets: tuple[int, int]  # the target cells the block makes
    held: slice  # the positions of the data that lie in the window
    place: np.ndarray  # where those lie in the window


def _indices(coords: np.ndarray, first: float, step: float, count: int, name: str) -> np.ndarray:
    """Return the number of the declared cell of each coordinate, counted from `first`."""
    at = (np.asarray(coords, dtype="float64") - first) / step - 0.5
    found = np.rint(at)
    if not found.size or not np.all((np.abs(at - found) <= _TOUCH) & (found >= 0) & (found < count)):
        raise ResamplingError(f"the coordinates of {name} do not lie on the declared grid")
    steps = np.diff(found)
    if not (np.all(steps > 0) or np.all(steps < 0)):
        raise ResamplingError(f"the coordinates of {name} repeat or turn back")
    return found.astype("int64")


def _axis_parts(line: _Line, held: np.ndarray, wanted: np.ndarray, block: int, extra: int) -> list[tuple]:
    """Return the runs of the wanted cells along one axis, as (positions, part or None, chosen).

    `chosen` numbers the wanted cells of a run among the target cells of its block.
    """
    first, stop = line.touched()
    owner = np.where(stop > first, first // block, -1)
    runs = []
    for number, group in groupby(range(len(wanted)), key=lambda at: owner[wanted[at]]):
        positions = list(group)
        span = slice(positions[0], positions[-1] + 1)
        part = None
        if number >= 0:
            low, high = np.searchsorted(owner[owner >= 0], [number, number + 1]) + int(np.argmax(owner >= 0))
            window = line.window(int(low), int(high), extra)
            inside = np.flatnonzero((held >= window[0]) & (held < window[1]))
            if inside.size:
                part = _Part(
                    window,
                    (int(low), int(high)),
                    slice(int(inside[0]), int(inside[-1]) + 1),
                    held[inside[0] : inside[-1] + 1] - window[0],
                )
        chosen = None if part is None else wanted[span] - part.targets[0]
        runs.append((len(positions), part, chosen))
    return runs


@dataclass(frozen=True)
class _Job:
    """What a task of one block of cells needs, as plain data."""

    how: Resampling
    crs: RasterCRS
    source: Affine
    target: Affine
    scale: tuple[float, float]
    rows: _Part
    columns: _Part
    chosen: tuple[np.ndarray, np.ndarray]
    weights: tuple[np.ndarray, np.ndarray]  # along rows and along columns
    whole: tuple[np.ndarray, np.ndarray]
    smallest_share: float
    steps: tuple


def _filled(job: _Job, data: np.ndarray) -> np.ndarray:
    """Return the input window of the block, missing where the data holds no cell."""
    rows, columns = job.rows, job.columns
    out = np.full((rows.window[1] - rows.window[0], columns.window[1] - columns.window[0]), np.nan)
    out[np.ix_(rows.place, columns.place)] = data
    return out


def _run(job: _Job, values: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """Return one call of the library: the window of values put on the target cells of the block."""
    source = xr.DataArray(
        values,
        coords={
            "y": job.source.f + job.source.e * (np.arange(values.shape[0]) + 0.5),
            "x": job.source.c + job.source.a * (np.arange(values.shape[1]) + 0.5),
        },
        dims=("y", "x"),
    )
    source = source.rio.write_crs(job.crs).rio.write_transform(job.source).rio.write_nodata(np.nan)
    out = source.rio.reproject(
        job.crs,
        shape=shape,
        transform=job.target,
        resampling=job.how,
        nodata=np.nan,
        XSCALE=job.scale[0],
        YSCALE=job.scale[1],
    )
    return np.asarray(out.values, dtype="float64")


def _block(values: np.ndarray, *shares: np.ndarray, job: _Job, timed: bool) -> np.ndarray:
    """Return the values, shares of time and shares of area of the wanted cells of one block.

    `shares` are the shares of time, when `timed`, and of area, when the input has them. The
    result has three layers, and the second is missing without a share of time.
    """
    window = _filled(job, values)
    covered = _filled(job, shares[0]) if timed else None
    ground = _filled(job, shares[-1]) if len(shares) > timed else None
    usable = np.isfinite(window)
    if covered is not None or ground is not None:
        usable &= np.outer(*job.whole) | divisible("area", covered, ground, job.steps)
    window = np.where(usable, window, np.nan)
    along_rows, along_columns = job.weights

    def summed(cells: np.ndarray) -> np.ndarray:
        # Over every target cell of the block, so that the bits do not follow the wanted cells.
        return along_rows @ cells @ along_columns.T

    used = summed(usable.astype("float64"))
    measured = usable.astype("float64") if ground is None else np.where(usable, ground, 0.0)
    area = used if ground is None else summed(measured)
    shape = used.shape
    # The average weighs every cell fully, so a cell measured in part enters with its value
    # times its share, and the result is put back on the measured area.
    weighed = ground is not None and job.how == Resampling.average
    result = _run(job, window * ground if weighed else window, shape)
    with np.errstate(invalid="ignore", divide="ignore"):
        if weighed:
            result = result * (used / area)
        share = np.minimum(area, 1.0)
        kept = (area > 0) & (share >= job.smallest_share - TOLERANCE)
        time_kept = np.full(shape, np.nan)
        if covered is not None:
            time_kept = np.where(area > 0, summed(np.where(usable, measured * covered, 0.0)) / area, 0.0)
    chosen = np.ix_(*job.chosen)
    return np.stack([np.where(kept, result, np.nan)[chosen], time_kept[chosen], share[chosen]])


def _blocks(values: np.ndarray, *shares: np.ndarray, job: _Job, timed: bool) -> np.ndarray:
    """Return `_block` of each time step of one run, each step computed on its own."""
    return np.stack(
        [_block(values[at], *(share[at] for share in shares), job=job, timed=timed) for at in range(values.shape[0])],
        axis=1,
    )


def _regrid(given: Sampled, wanted: Window, how: Resampling, smallest_share: float, block: int, most: int) -> Sampled:
    """Put `given` on the wanted cells; `most` is the extra cells the margin of the method covers."""
    source, target = given.grid, wanted.grid
    if source is None:
        raise ResamplingError("the values are on no grid")
    if not same_crs(source.crs, target.crs):
        raise ResamplingError(f"two coordinate systems, {source.crs!r} and {target.crs!r}, are not supported")
    try:
        x_dim, y_dim = given.values.rio.x_dim, given.values.rio.y_dim
    except rioxarray.exceptions.MissingSpatialDimensionError as exc:
        raise ResamplingError("the values state no dimensions of a grid") from exc
    for dim in (x_dim, y_dim):
        if dim not in given.values.coords or given.values[dim].ndim != 1:
            raise ResamplingError(f"the grid has no coordinates along {dim!r}, or is turned or skewed")
    if given.values.dims != ("time", y_dim, x_dim):
        given = replace(
            given,
            values=given.values.transpose("time", y_dim, x_dim),
            time_share=None if given.time_share is None else given.time_share.transpose("time", y_dim, x_dim),
            area_share=None if given.area_share is None else given.area_share.transpose("time", y_dim, x_dim),
        )

    dx, dy = (source.x[1] - source.x[0]) / source.nx, (source.y[1] - source.y[0]) / source.ny
    tdx, tdy = (target.x[1] - target.x[0]) / target.nx, (target.y[1] - target.y[0]) / target.ny
    columns = _Line(source.nx, (target.x[0] - source.x[0]) / dx, tdx / dx, target.nx)
    rows = _Line(source.ny, (source.y[1] - target.y[1]) / dy, tdy / dy, target.ny)
    for line in (columns, rows):
        if min(line.cells, line.start + line.width * line.targets) - max(0.0, line.start) <= _TOUCH:
            raise ResamplingError("the two grids share no ground")

    held_x = _indices(given.values[x_dim].values, source.x[0], dx, source.nx, x_dim)
    held_y = _indices(given.values[y_dim].values, source.y[1], -dy, source.ny, y_dim)
    if wanted.x is None:
        wanted_x = np.arange(target.nx)
        x = target.x[0] + (wanted_x + 0.5) * tdx
    else:
        x = np.asarray(wanted.x, dtype="float64")
        wanted_x = _indices(x, target.x[0], tdx, target.nx, "the wanted x")
    if wanted.y is None:
        wanted_y = np.arange(target.ny)
        if held_y[0] > held_y[-1]:
            wanted_y = wanted_y[::-1]
        y = target.y[1] - (wanted_y + 0.5) * tdy
    else:
        y = np.asarray(wanted.y, dtype="float64")
        wanted_y = _indices(y, target.y[1], -tdy, target.ny, "the wanted y")

    extra = [0, 0]
    if how == Resampling.bilinear:
        extra = [int(np.ceil(line.width / 2 - _TOUCH)) for line in (rows, columns)]
        if max(extra) > most:
            raise ResamplingError(
                f"bilinear covers target cells up to {2 * most} input cells wide, "
                f"not {max(rows.width, columns.width):g}"
            )
    parts_y = _axis_parts(rows, held_y, wanted_y, block, extra[0])
    parts_x = _axis_parts(columns, held_x, wanted_x, block, extra[1])
    crs = RasterCRS.from_user_input(source.crs)

    def job(row: _Part, column: _Part, chosen: tuple) -> _Job:
        return _Job(
            how,
            crs,
            Affine(dx, 0, source.x[0] + column.window[0] * dx, 0, -dy, source.y[1] - row.window[0] * dy),
            Affine(tdx, 0, target.x[0] + column.targets[0] * tdx, 0, -tdy, target.y[1] - row.targets[0] * tdy),
            (dx / tdx, dy / tdy),
            row,
            column,
            chosen,
            (rows.weights(row.window, row.targets), columns.weights(column.window, column.targets)),
            (rows.whole(row.window), columns.whole(column.window)),
            float(smallest_share),
            given.steps,
        )

    jobs = [
        [
            (
                (height, width),
                None if row is None or column is None else job(row, column, (chosen_y, chosen_x)),
                row,
                column,
            )
            for width, column, chosen_x in parts_x
        ]
        for height, row, chosen_y in parts_y
    ]
    timed = given.time_share is not None
    arrays = [
        array.data if isinstance(array.data, da.Array) else da.from_array(array.data)
        for array in (given.values, given.time_share, given.area_share)
        if array is not None
    ]
    # The graph has one task for each block and run of time steps, however long a run is.
    steps = arrays[0].chunks[0]
    arrays = [array.rechunk({0: steps}) for array in arrays]
    grids = ([], [], [])
    for line in jobs:
        cells = ([], [], [])
        for (height, width), task, row, column in line:
            if task is None:
                shape, chunks = (given.values.sizes["time"], height, width), (steps, height, width)
                empty = da.zeros(shape, chunks=chunks)
                made = (da.full(shape, np.nan, chunks=chunks), empty, empty)
            else:
                # Shares what lies before it with the other blocks.
                windows = [array[:, row.held, column.held].rechunk({1: -1, 2: -1}) for array in arrays]
                made = da.map_blocks(
                    _blocks,
                    *windows,
                    job=task,
                    timed=timed,
                    new_axis=0,
                    chunks=((3,), steps, (height,), (width,)),
                    meta=np.empty((0, 0, 0, 0)),
                )
            for item, found in zip(made, cells, strict=True):
                found.append(item)
        for found, grid in zip(cells, grids, strict=True):
            grid.append(found)
    values, times, areas = (da.block(grid) for grid in grids)

    coords = {
        name: coord
        for name, coord in given.values.coords.items()
        if not {x_dim, y_dim} & set(coord.dims) and name != "spatial_ref"
    }
    coords |= {y_dim: (y_dim, y, given.values[y_dim].attrs), x_dim: (x_dim, x, given.values[x_dim].attrs)}

    def array(cells: da.Array) -> xr.DataArray:
        return xr.DataArray(cells, coords=coords, dims=("time", y_dim, x_dim), name=given.values.name)

    return replace(
        given,
        values=array(values),
        time_share=array(times) if timed else None,
        area_share=array(areas),
        grid=target,
    )


@replaces("hydro_fetch.resampling.legacy:average_one_area", pair_id="grid-average-blocks")
def average(given: Sampled, wanted: Window, *, smallest_share: float, block_cells: int) -> Sampled:
    """Take the mean of the input cells, weighted by the area they share with the target cell."""
    return _regrid(given, wanted, Resampling.average, smallest_share, block_cells, 0)


def nearest(given: Sampled, wanted: Window, *, smallest_share: float, block_cells: int) -> Sampled:
    """Take the input cell under the centre of the target cell."""
    return _regrid(given, wanted, Resampling.nearest, smallest_share, block_cells, 0)


def bilinear(given: Sampled, wanted: Window, *, smallest_share: float, block_cells: int, margin_cells: int) -> Sampled:
    """Interpolate between the input cells around the centre of the target cell."""
    return _regrid(given, wanted, Resampling.bilinear, smallest_share, block_cells, margin_cells - block_cells)
