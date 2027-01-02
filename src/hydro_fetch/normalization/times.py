"""The times of a product, and the mark for one the source lacks."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.failures import ProcessingError

__all__ = ["expected", "place"]

_INTERVAL_END = "interval_end"


def _days(stamps: np.ndarray, position: str) -> np.ndarray:
    """Return the UTC day each stamp belongs to: the one its interval lies in."""
    if position == _INTERVAL_END:
        stamps = stamps - np.timedelta64(1, "ns")
    return stamps.astype("datetime64[D]")


def expected(days: Sequence[date], timestep: str, position: str) -> np.ndarray:
    """Return the stamps of the whole UTC days from the first to the last of `days`.

    Args:
        days: The first and the last day.
        timestep: The time step as an ISO 8601 duration.
        position: Where a stamp stands in its interval. At `interval_end` the stamps run from the
            first step after 00:00 to 00:00 of the day after the last.
    """
    first, last = days
    step = pd.Timedelta(timestep).to_timedelta64()
    start = np.datetime64(first, "ns")
    stamps = np.arange(start, np.datetime64(last + timedelta(days=1), "ns"), step)
    return stamps + step if position == _INTERVAL_END else stamps


def place(data: xr.Dataset, stamps: np.ndarray, position: str, lost: Iterable[date]) -> xr.Dataset:
    """Put `data` on the expected `stamps` and mark the times the source lacks. No value is read.

    Stamps outside the days of `stamps` are left out. The stamps of a day in `lost` are absent,
    whatever file holds them. An absent time has missing values, and the coordinate
    `source_has_time` says no for it. A coordinate `source_has_time` that `data` already has, per
    time or per time and station, is kept for the times it holds. At an absent time a whole number
    is the first of its ``flag_values``, or -1 without them.

    Args:
        data: Records with one stamp each on `time`.
        stamps: The stamps of whole days, as `expected` gives them.
        position: Where a stamp stands in its interval.
        lost: The days accepted as lost.

    Raises:
        ProcessingError: A stamp inside the days is not one of `stamps`.
    """
    times = data["time"].values
    held = _days(times, position)
    span = _days(stamps[[0, -1]], position)
    inside = (held >= span[0]) & (held <= span[1])
    unexpected = np.flatnonzero(inside & ~np.isin(times, stamps))
    if unexpected.size:
        index = unexpected[0]
        file = f"{data['source_file'].values[index]}: " if "source_file" in data.coords else ""
        raise ProcessingError(
            f"{file}the time {np.datetime_as_string(times[index], unit='s')} is not a time stamp of the time step"
        )
    absent_days = np.array(list(lost), dtype="datetime64[D]")
    data = data.isel(time=np.flatnonzero(inside & ~np.isin(held, absent_days)))
    if "source_has_time" not in data.coords:
        data = data.assign_coords(source_has_time=("time", np.ones(data.sizes["time"], dtype=bool)))
    fill = {}
    for name, variable in data.variables.items():
        if name != "time" and "time" in variable.dims:
            if variable.dtype.kind == "b":
                fill[name] = False
            elif variable.dtype.kind in "USO":
                fill[name] = ""
            elif variable.dtype.kind in "fc":
                fill[name] = np.nan
            elif variable.dtype.kind in "iu":
                # The first of `flag_values` stands for not stated; -1 where there are none.
                fill[name] = variable.dtype.type(variable.attrs.get("flag_values", (-1,))[0])
    return data.reindex(time=stamps, fill_value=fill)
