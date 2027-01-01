"""The carrier the steps pass on, the shares of time and area, and when a value may be divided.

A share is the part of a whole period or cell for which the input holds a valid value.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np
import xarray as xr

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep

__all__ = ["FULL", "TOLERANCE", "ResamplingError", "Sampled", "divisible", "in_time"]

# A share counts as full from 1 - TOLERANCE, and the smallest accepted share has the same margin.
TOLERANCE = 1e-9
FULL = 1 - TOLERANCE
# The decision whose steps put a value together from parts, in each direction of a cut.
_PUT_TOGETHER = {"time": "temporal_reducer", "area": "spatial_method"}


class ResamplingError(ValueError):
    """A step of resampling cannot be applied to what it was given."""


@dataclass(frozen=True)
class Sampled:
    """One variable as the steps pass it on.

    `values` is a lazy array whose first dimension is `time`. `time_share` and `area_share` have
    its shape, or are None when every valid value is fully covered. `grid` is the grid of the
    cells, or None for stations and where the reader did not need it. `steps` holds all recorded
    steps behind the values.
    """

    values: xr.DataArray
    time_share: xr.DataArray | None
    area_share: xr.DataArray | None
    kind: str
    unit: str
    timestep: str
    position: str
    grid: Grid | None = None
    steps: tuple[MethodStep, ...] = ()


def in_time(parts: Sequence[Sampled]) -> Sampled:
    """Return the results of one step over consecutive runs of periods as one, in that order."""
    if len(parts) == 1:
        return parts[0]

    def joined(name: str) -> xr.DataArray | None:
        arrays = [getattr(part, name) for part in parts]
        if arrays[0] is None:
            return None
        return xr.concat(arrays, dim="time", coords="minimal", compat="override")

    return replace(parts[0], **{name: joined(name) for name in ("values", "time_share", "area_share")})


def divisible(
    direction: str,
    time_share: np.ndarray | None,
    area_share: np.ndarray | None,
    steps: Sequence[MethodStep],
) -> np.ndarray | bool:
    """Where a value may be divided by a cut in `direction`, which is `time` or `area`.

    Its share in the direction of the cut is full. Its share in the other direction is full too,
    unless the recorded steps show that the value was never put together from parts in the
    direction of the cut. A share that is None is full.
    """
    along, across = (time_share, area_share) if direction == "time" else (area_share, time_share)
    found: np.ndarray | bool = True if along is None else along >= FULL
    if across is not None and any(step.decision == _PUT_TOGETHER[direction] for step in steps):
        found = found & (across >= FULL)
    return found
