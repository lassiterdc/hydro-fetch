"""Months and years on the UTC calendar, and the periods that begin on a day accepted as lost.

Times are integers of nanoseconds since 1970-01-01T00:00 UTC. This module holds no data values.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date, timedelta

import numpy as np

__all__ = ["calendar_borders", "on_days"]

_UNITS = {"P1M": "M", "P1Y": "Y"}
_DAY_NANOSECONDS = 86_400 * 10**9


def calendar_borders(timestep: str, days: Sequence[date]) -> np.ndarray:
    """Return the borders of the months (`P1M`) or years (`P1Y`) from the first day to the last.

    Days that do not begin and end such a period are refused, so a value for part of a month is
    never given as a monthly value.
    """
    first, last = days
    ends = (first, last + timedelta(days=1))
    start, stop = (np.datetime64(day, _UNITS[timestep]) for day in ends)
    if any(
        border.astype("datetime64[D]") != np.datetime64(day) for border, day in zip((start, stop), ends, strict=True)
    ):
        raise ValueError(f"the days {first} to {last} do not begin and end a period of {timestep}")
    return np.arange(start, stop + np.timedelta64(1, _UNITS[timestep])).astype("datetime64[ns]").astype("int64")


def on_days(starts: np.ndarray, days: Collection[date]) -> np.ndarray:
    """Return where a period that starts at `starts` begins on one of the UTC `days`."""
    return np.isin(starts // _DAY_NANOSECONDS, np.array(sorted(days), dtype="datetime64[D]").astype("int64"))
