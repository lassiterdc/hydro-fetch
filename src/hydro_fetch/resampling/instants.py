"""The two readings of a rate given at an instant, each one option of `instant_rate_period`.

A reading stands for at most one declared time step, so an absent stamp stays absent and no value
changes. The readings kept are those whose period lies within the wanted days.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from hydro_fetch.markers import replaces
from hydro_fetch.resampling.periods import INSTANT, Periods, input_periods, nanoseconds
from hydro_fetch.resampling.share import ResamplingError, Sampled

__all__ = ["from_stamp", "to_stamp"]


def _state(given: Sampled, wanted: Periods, position: str) -> Sampled:
    if given.kind != "rate" or given.position != INSTANT:
        raise ResamplingError(f"only a rate at an instant gets a period, not a {given.kind} at {given.position}")
    stamps = given.values["time"].values
    try:
        input_periods(stamps, given.timestep, given.position)
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc
    times = nanoseconds(stamps)
    first, end = wanted.starts[0], wanted.ends[-1]
    inside = (times >= first) & (times < end) if position == "interval_start" else (times > first) & (times <= end)
    keep = np.flatnonzero(inside)
    return replace(
        given,
        values=given.values.isel(time=keep),
        time_share=None if given.time_share is None else given.time_share.isel(time=keep),
        area_share=None if given.area_share is None else given.area_share.isel(time=keep),
        position=position,
    )


@replaces("hydro_fetch.resampling.legacy:fill_forward", pair_id="rate-from-stamp")
def from_stamp(given: Sampled, wanted: Periods) -> Sampled:
    """State that each rate holds from its stamp for one time step."""
    return _state(given, wanted, "interval_start")


@replaces("hydro_fetch.resampling.legacy:fill_backward", pair_id="rate-to-stamp")
def to_stamp(given: Sampled, wanted: Periods) -> Sampled:
    """State that each rate holds for the one time step before its stamp."""
    return _state(given, wanted, "interval_end")
