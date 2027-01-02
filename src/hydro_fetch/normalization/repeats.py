"""Two records of one time: the option that settles them, and the join of a series of records."""

from __future__ import annotations

import dask
import dask.array as da
import numpy as np
import xarray as xr

from hydro_fetch.failures import ProcessingError
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import implementation, resolve

__all__ = ["DECISION", "join", "refuse"]

DECISION = "duplicate_records"
_NOT_COMPARED = "source_file"


def _equal(first: np.ndarray, second: np.ndarray) -> bool:
    """Whether two arrays hold the same values, a missing one equal to a missing one."""
    return np.array_equal(first, second, equal_nan=first.dtype.kind in "fcmM")


def refuse(first: xr.Dataset, second: xr.Dataset) -> xr.Dataset:
    """Return the record when `first` and `second` are one, and refuse them otherwise.

    Every variable and coordinate is compared except `source_file`.

    Raises:
        ProcessingError: The records differ; the message names the time and what differs.
    """
    different = [
        str(name)
        for name in first.variables
        if name != _NOT_COMPARED and not _equal(first[name].values, second[name].values)
    ]
    if different:
        time = np.datetime_as_string(first["time"].values[0], unit="s")
        files = ""
        if _NOT_COMPARED in first.coords:
            files = f" (files {first[_NOT_COMPARED].values[0]} and {second[_NOT_COMPARED].values[0]})"
        raise ProcessingError(f"two records of {time}{files} differ in {', '.join(different)}")
    return first


def _values(record: xr.Dataset, name: str) -> np.ndarray:
    return record[name].values


def _settle(first: xr.Dataset, second: xr.Dataset, option) -> xr.Dataset:
    """Return the record `option` makes of two, without working out a value that is not yet read."""
    lazy = [name for name, variable in first.data_vars.items() if variable.chunks is not None]
    if not lazy:
        return option(first, second)
    # The coordinates are in memory and are settled now; the values when they are read.
    record = option(first.drop_vars(lazy), second.drop_vars(lazy))
    pair = dask.delayed(option, pure=True)(first, second)
    for name in lazy:
        variable = first[name]
        values = da.from_delayed(
            dask.delayed(_values, pure=True)(pair, name), shape=variable.shape, dtype=variable.dtype
        )
        record[name] = (variable.dims, values, variable.attrs)
    return record


def join(data: xr.Dataset, option: str = "refuse") -> tuple[xr.Dataset, MethodStep]:
    """Return `data` with one record for each time stamp, and the step of the option used.

    Args:
        data: Records on `time`; a stamp may repeat.
        option: An option of the decision `duplicate_records`.
    """
    step = resolve(DECISION, option)
    times = data["time"].values
    _, inverse, counts = np.unique(times, return_inverse=True, return_counts=True)
    repeated = counts[inverse] > 1
    if not repeated.any():
        return data, step
    settle = implementation(step)
    records = []
    for group in np.flatnonzero(counts > 1):
        first, *others = (data.isel(time=[index]) for index in np.flatnonzero(inverse == group))
        for other in others:
            first = _settle(first, other, settle)
        records.append(first)
    # These records are taken from one dataset, so the other dimensions already agree.
    joined = xr.concat(
        [data.isel(time=np.flatnonzero(~repeated)), *records],
        dim="time",
        data_vars="all",
        coords="minimal",
        compat="override",
    )
    return joined.sortby("time"), step
