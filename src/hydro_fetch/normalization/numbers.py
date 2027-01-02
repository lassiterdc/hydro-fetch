"""The number format of stored values: whole numbers of a stated step."""

from __future__ import annotations

from functools import partial

import numpy as np
import xarray as xr

from hydro_fetch.normalization.values import by_field, refuse_cells

__all__ = ["FILL", "MOST_STEPS", "whole"]

FILL = np.int32(np.iinfo(np.int32).min)
"""The whole number that stands for a missing value."""
MOST_STEPS = 2**23
"""The most steps a value may have, so that it reads back equal at 32 bits."""


def _whole(field: np.ndarray, time: np.datetime64, files: np.ndarray, *, step: float) -> np.ndarray:
    missing = np.isnan(field)
    steps = np.rint(field.astype(np.float64) / step)
    off = ~missing & ((steps * step).astype(np.float32) != field)
    refuse_cells(off, field, time, files, f"is no whole number of steps of {step}")
    refuse_cells(~missing & (np.abs(steps) > MOST_STEPS), field, time, files, f"has more than {MOST_STEPS} steps")
    steps[missing] = FILL
    return steps.astype(np.int32)


def whole(values: xr.DataArray, source_file: xr.DataArray, step: float | None) -> xr.DataArray:
    """Return `values` as 32-bit whole numbers of `step`, or unchanged without a step.

    The whole numbers carry the attributes `scale_factor`, the step, and `_FillValue`. The checks
    run while the values are read.

    Args:
        values: 32-bit numbers on `time` and other dimensions, NaN where missing.
        source_file: The name of the file of each time, or of each time and station.
        step: The step as the description states it, or None.

    Raises:
        ProcessingError: When read, a value lies between two steps or has more than `MOST_STEPS`.
    """
    if step is None:
        return values
    out = by_field(values, source_file, partial(_whole, step=step), np.int32)
    out.attrs = {**values.attrs, "scale_factor": step, "_FillValue": FILL}
    return out
