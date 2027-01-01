"""The old rules that the current methods replace, each an option of the same decision.

`sum_scaled_up` takes the mean of what is there times the full length of the new period.
`fill_forward` and `fill_backward` carry each reading minute by minute to the next, or back to the
last, stamp over a gap of any length. `average_one_area` calls the library once on the whole
area, with the fill of uncovered cells as the old function has it. `pair_id` and
`ledger_version` name the ledger rows of the departure, and no value follows from them.

The values are those of the old texts, also where data is missing, so nothing here applies a
smallest share.
"""

from __future__ import annotations

from dataclasses import replace

import dask
import dask.array as da
import numpy as np
import rioxarray  # noqa: F401  (registers the `rio` accessor)
import xarray as xr
from rasterio.enums import Resampling

from hydro_fetch.product.options import load_registry
from hydro_fetch.resampling.grids import Window, same_crs
from hydro_fetch.resampling.periods import (
    INSTANT,
    SECOND,
    Periods,
    contributions,
    input_periods,
    nanoseconds,
    step_seconds,
)
from hydro_fetch.resampling.reducers import held_periods
from hydro_fetch.resampling.share import ResamplingError, Sampled

__all__ = ["average_one_area", "fill_backward", "fill_forward", "mean_present", "scaled_up", "sum_scaled_up"]

_HOUR = 3600
_DAY = 86_400
_PERIOD_START = "interval_start"
# The old function read values from this size on as the marker of no data, and wrote 0.
_NO_DATA = 3.403e37


def mean_present(values: np.ndarray) -> np.ndarray:
    """Return the mean along the first axis of the values that are there, missing where none is.

    The sum keeps the dtype and order of `numpy.nanmean`, which gives the old means.
    """
    present = ~np.isnan(values)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.sum(np.where(present, values, 0), axis=0, dtype=values.dtype) / present.sum(
            axis=0, dtype=values.dtype
        )


def _full_seconds(start: int, timestep: str, seconds: int) -> int:
    """Return the length the old code gave the period of `timestep` that begins at `start`."""
    if timestep != "P1Y":
        return seconds
    year = int(np.datetime64(int(start), "ns").astype("datetime64[Y]").astype(int)) + 1970
    return (366 if year % 4 == 0 else 365) * _DAY


def scaled_up(
    mean: np.ndarray, start: int, timestep: str, seconds: int, *, amounts_of: str | None = None
) -> np.ndarray:
    """Scale the mean of what is there to the full period of `timestep` that begins at `start`.

    `start` is in nanoseconds and `seconds` is the calendar length of the period. A mean of rates
    is multiplied by the hours. A mean of amounts over periods of `amounts_of` is multiplied by
    the number of such periods. Every fourth year has 366 days.
    """
    full = _full_seconds(start, timestep, seconds)
    if amounts_of is None:
        return mean * (full / _HOUR)
    if amounts_of == timestep:
        return mean
    if amounts_of == "P1M":
        return mean * 12
    return mean * (full // step_seconds(amounts_of))


def _period(
    values: np.ndarray,
    covered: np.ndarray | None,
    ground: np.ndarray | None,
    lengths: np.ndarray,
    start: int,
    timestep: str,
    seconds: int,
    amounts_of: str | None,
) -> tuple:
    """Return the value, the share of time and the share of area of one new period."""
    out = scaled_up(mean_present(values), start, timestep, seconds, amounts_of=amounts_of)
    used = np.where(np.isfinite(values), lengths.reshape((-1,) + (1,) * (values.ndim - 1)), 0.0)
    if covered is not None:
        used = used * covered
    measured = used.sum(axis=0)
    share = np.minimum(measured / seconds, 1.0)
    area = None
    if ground is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            area = np.where(measured > 0, np.where(used > 0, ground * used, 0.0).sum(axis=0) / measured, 0.0)
    return out, share, area


def _lazy(array: xr.DataArray) -> da.Array:
    return array.data if isinstance(array.data, da.Array) else da.from_array(np.asarray(array.data))


def sum_scaled_up(given: Sampled, wanted: Periods, *, timestep: str, pair_id: str, ledger_version: str) -> Sampled:
    """Take the mean of what is there in each new period times the full length of that period."""
    if given.position == INSTANT or given.kind not in ("rate", "amount"):
        raise ResamplingError(f"sum_scaled_up does not accept a {given.kind} at {given.position}")
    units = load_registry().units
    if given.unit != units[given.kind]:
        raise ResamplingError(f"sum_scaled_up takes a {given.kind} in {units[given.kind]!r}, not in {given.unit!r}")
    try:
        starts, ends = held_periods(given.values["time"].values, given.timestep, given.position)
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc
    values = _lazy(given.values)
    covered = None if given.time_share is None else _lazy(given.time_share)
    ground = None if given.area_share is None else _lazy(given.area_share)
    space = values.shape[1:]
    amounts_of = given.timestep if given.kind == "amount" else None

    parts = ([], [], [])
    for start, inside in zip(wanted.starts, contributions(starts, ends, wanted), strict=True):
        if not all(whole for _, _, whole in inside):
            raise ResamplingError("sum_scaled_up: an input period does not lie whole in one new period")
        index = [item[0] for item in inside]
        held = slice(index[0], index[-1] + 1) if index else slice(0, 0)
        made = dask.delayed(_period, nout=3)(
            values[held],
            None if covered is None else covered[held],
            None if ground is None else ground[held],
            (ends[held] - starts[held]) / SECOND,
            int(start),
            wanted.timestep,
            wanted.seconds,
            amounts_of,
        )
        for part, found, dtype in zip(made, parts, (values.dtype, "float64", "float64"), strict=True):
            found.append(da.from_delayed(part, space, dtype=dtype))

    coords = {name: coord for name, coord in given.values.coords.items() if "time" not in coord.dims}
    coords["time"] = wanted.starts.astype("datetime64[ns]")

    def array(found: list) -> xr.DataArray:
        out = xr.DataArray(da.stack(found), coords=coords, dims=given.values.dims)
        out["time"].attrs = dict(given.values["time"].attrs)
        return out

    return replace(
        given,
        values=array(parts[0]),
        time_share=array(parts[1]),
        area_share=None if ground is None else array(parts[2]),
        kind="amount",
        unit=units["amount"],
        timestep=wanted.timestep,
        position=_PERIOD_START,
    )


def _push(values: np.ndarray, axis: int, dtype: np.dtype | None = None, out: None = None) -> np.ndarray:
    """Carry each value over the missing ones that follow it along `axis`."""
    shape = [1] * values.ndim
    shape[axis] = -1
    at = np.where(np.isnan(values), 0, np.arange(values.shape[axis]).reshape(shape))
    return np.take_along_axis(values, np.maximum.accumulate(at, axis=axis), axis=axis)


def _carried(values: xr.DataArray) -> xr.DataArray:
    """Return `values` with each missing reading of a cell filled by the reading before it."""
    data = da.reductions.cumreduction(
        _push, lambda before, after: np.where(np.isnan(after), before, after), np.nan, _lazy(values), 0, values.dtype
    )
    return values.copy(data=data)


def _fill(given: Sampled, wanted: Periods, *, backward: bool) -> Sampled:
    if given.kind != "rate" or given.position != INSTANT:
        raise ResamplingError(f"only a rate at an instant is filled, not a {given.kind} at {given.position}")
    stamps = given.values["time"].values
    try:
        input_periods(stamps, given.timestep, given.position)
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc
    times = nanoseconds(stamps)
    # No minute comes before the first stamp, and a backward fill ends at the last one.
    first = times[0] if times.size else wanted.ends[-1]
    last = times[-1] if times.size and backward else wanted.ends[-1]
    minutes = wanted.starts[(wanted.starts >= first) & (wanted.starts <= last)]
    index = np.searchsorted(times, minutes, side="left" if backward else "right") - (0 if backward else 1)
    # A backward fill keeps a missing reading, as the old resampling of a table did.
    values = given.values if backward else _carried(given.values)

    def filled(array: xr.DataArray | None) -> xr.DataArray | None:
        if array is None:
            return None
        return array.isel(time=index).assign_coords(time=minutes.astype("datetime64[ns]"))

    return replace(
        given,
        values=filled(values),
        time_share=filled(given.time_share),
        area_share=filled(given.area_share),
        timestep=wanted.timestep,
        position=_PERIOD_START,
    )


def fill_forward(given: Sampled, wanted: Periods, *, timestep: str, pair_id: str, ledger_version: str) -> Sampled:
    """Give each minute from the first stamp on the last reading at or before it."""
    return _fill(given, wanted, backward=False)


def fill_backward(given: Sampled, wanted: Periods, *, timestep: str, pair_id: str, ledger_version: str) -> Sampled:
    """Give each minute up to the last stamp the first reading at or after it, as if it began there."""
    return _fill(given, wanted, backward=True)


def average_one_area(given: Sampled, wanted: Window, *, pair_id: str, ledger_version: str) -> Sampled:
    """Average in one call over the whole area; a cell the old function read as no data is 0."""
    source, target = given.grid, wanted.grid
    if source is None:
        raise ResamplingError("the values are on no grid")
    if not same_crs(source.crs, target.crs):
        raise ResamplingError(f"two coordinate systems, {source.crs!r} and {target.crs!r}, are not supported")
    x_dim, y_dim = given.values.rio.x_dim, given.values.rio.y_dim
    held_y = given.values[y_dim].values
    x = wanted.x
    if x is None:
        x = target.x[0] + (np.arange(target.nx) + 0.5) * (target.x[1] - target.x[0]) / target.nx
    y = wanted.y
    if y is None:
        y = target.y[1] - (np.arange(target.ny) + 0.5) * (target.y[1] - target.y[0]) / target.ny
        if held_y[0] < held_y[-1]:
            y = y[::-1]
    if min(len(x), len(y), given.values.sizes[x_dim], given.values.sizes[y_dim]) < 2:
        # The old function takes the cell size from the coordinates, and one coordinate states none.
        raise ResamplingError("average_one_area needs two cells or more along each axis of both grids")
    like = xr.DataArray(np.zeros((len(y), len(x))), coords={"y": y, "x": x}, dims=("y", "x"))
    like = like.rio.write_crs(source.crs).rio.set_spatial_dims("x", "y")

    def averaged(array: xr.DataArray | None) -> xr.DataArray | None:
        if array is None:
            return None
        moved = array.transpose("time", y_dim, x_dim).rename({y_dim: "y", x_dim: "x"})
        moved = moved.rio.write_crs(source.crs).rio.set_spatial_dims("x", "y")
        out = moved.rio.reproject_match(like, resampling=Resampling.average).rename({"y": y_dim, "x": x_dim})
        # As the old function wrote it, which also leaves no attribute on the values or coordinates.
        return xr.where(out >= _NO_DATA, 0, out)

    return replace(
        given,
        values=averaged(given.values),
        time_share=averaged(given.time_share),
        area_share=None,
        grid=target,
    )
