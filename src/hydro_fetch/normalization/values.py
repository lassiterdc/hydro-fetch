"""Codes, units and the refusal of a value the source cannot hold."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Protocol

import dask.array as da
import numpy as np
import xarray as xr

from hydro_fetch.failures import ProcessingError

__all__ = ["Stated", "by_field", "clean", "refuse_cells"]

_NEVER_NEGATIVE = ("rate", "amount")


class Stated(Protocol):
    """What a description states about the numbers of its files."""

    codes: Mapping[float, str]
    packed: float | None
    to_registered: float


def refuse_cells(bad: np.ndarray, field: np.ndarray, time: np.datetime64, files: np.ndarray, what: str) -> None:
    """Refuse a field with a cell marked in `bad`.

    Raises:
        ProcessingError: Names the time, the file, the first such value and the number of cells.
    """
    if not bad.any():
        return
    index = int(np.flatnonzero(bad)[0])
    file = files if files.ndim == 0 else files.ravel()[index]
    raise ProcessingError(
        f"{file}: at {np.datetime_as_string(time, unit='s')} the value {field.ravel()[index].item()} {what}, "
        f"in {int(bad.sum())} cell(s) of the field"
    )


def _block(
    block: np.ndarray,
    convert: Callable[..., np.ndarray],
    times: np.ndarray,
    files: np.ndarray,
    dtype: type,
    block_info: Mapping | None = None,
) -> np.ndarray:
    location = None if block_info is None else block_info[0]["array-location"]
    start = 0 if location is None else location[0][0]
    # A file per time and station is cut as the block is.
    rest = () if location is None or files.ndim == 1 else tuple(slice(*one) for one in location[1:])
    out = np.empty(block.shape, dtype=dtype)
    for index, field in enumerate(block):
        time = start + index
        out[index] = convert(field, times[time], np.asarray(files[(time, *rest)]))
    return out


def by_field(
    values: xr.DataArray, source_file: xr.DataArray, convert: Callable[..., np.ndarray], dtype: type
) -> xr.DataArray:
    """Return `convert(field, time, files)` of each time of `values`, inside the blocks of a lazy array.

    `source_file` names the file of each time, or of each time and station.
    """
    values = values.transpose("time", ...)
    run = partial(_block, convert=convert, times=values["time"].values, files=source_file.values, dtype=dtype)
    data = values.data
    if isinstance(data, da.Array):
        out = data.map_blocks(run, dtype=dtype, meta=np.empty((0,) * data.ndim, dtype=dtype))
    else:
        out = run(values.values)
    return values.copy(data=out)


def _clean(
    field: np.ndarray,
    time: np.datetime64,
    files: np.ndarray,
    *,
    codes: np.ndarray,
    factor: float,
    never_negative: bool,
) -> np.ndarray:
    coded = np.isin(field, codes)
    if np.isnan(codes).any():
        coded |= np.isnan(field)
    bad = np.isinf(field)
    refuse_cells(bad, field, time, files, "is infinite")
    bad = ~coded & np.isnan(field)
    refuse_cells(bad, field, time, files, "is not a number and no code of the source")
    if never_negative:
        refuse_cells(~coded & (field < 0), field, time, files, "is below zero and no code of the source")
    out = (field.astype(np.float64) * factor).astype(np.float32)
    out[coded] = np.nan
    return out


def clean(number: xr.DataArray, source_file: xr.DataArray, quantity: Stated, kind: str) -> xr.DataArray:
    """Return the values of `number` in the registered unit as 32-bit numbers, codes as missing.

    Each value is the number of the file times the step of the file times the factor to the
    registered unit, worked out in 64 bits and rounded once. The checks run while the values are
    read.

    Args:
        number: The numbers as the file holds them, on `time` and other dimensions.
        source_file: The name of the file of each time, or of each time and station.
        quantity: The codes, step and factor of the quantity, as a description states them.
        kind: The kind of the quantity; a rate and an amount cannot be below zero.

    Raises:
        ProcessingError: When read, a field holds an infinite number, one that is not a number
            and no code, or for a rate or amount one below zero that is no code.
    """
    convert = partial(
        _clean,
        codes=np.array(list(quantity.codes), dtype=np.float64),
        factor=(1.0 if quantity.packed is None else quantity.packed) * quantity.to_registered,
        never_negative=kind in _NEVER_NEGATIVE,
    )
    return by_field(number, source_file, convert, np.float32)
