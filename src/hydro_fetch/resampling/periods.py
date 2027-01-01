"""The start and end of input and output periods on the UTC calendar, and their overlaps.

Times are integers of nanoseconds since 1970-01-01T00:00 UTC. Every fixed time step divides a UTC
day, so periods counted from 1970 are the periods counted from 00:00 of each day. Months and years
have unequal lengths, so each is a `Periods` of its own. This module holds no data values.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

from hydro_fetch.product.options import WHOLE_PERIODS
from hydro_fetch.resampling.calendar import calendar_borders

__all__ = [
    "INSTANT",
    "POSITIONS",
    "SECOND",
    "Periods",
    "contributions",
    "input_periods",
    "nanoseconds",
    "periods",
    "step_seconds",
    "wanted_periods",
]

SECOND = 10**9
_DAY_SECONDS = 86_400
INSTANT = "instantaneous"
POSITIONS = ("interval_start", "interval_end", INSTANT)
_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


@dataclass(frozen=True)
class Periods:
    """Periods of one time step and one length over whole UTC days, in the order of time."""

    timestep: str
    seconds: int
    starts: np.ndarray
    ends: np.ndarray


def step_seconds(timestep: str) -> int:
    """Return the seconds of a fixed time step that divides a UTC day, or raise ValueError."""
    match = _DURATION.fullmatch(timestep) if isinstance(timestep, str) else None
    if match is not None:
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        total = days * _DAY_SECONDS + hours * 3600 + minutes * 60 + seconds
        if total and _DAY_SECONDS % total == 0:
            return total
    raise ValueError(f"time step {timestep!r} is not a whole number of seconds that divides a UTC day")


def nanoseconds(stamps: np.ndarray) -> np.ndarray:
    """Return time stamps as integers of nanoseconds."""
    return np.asarray(stamps).astype("datetime64[ns]").astype("int64")


def periods(timestep: str, days: Sequence[date]) -> Periods:
    """Return the periods of `timestep` from 00:00 of the first day to the end of the last day."""
    seconds = step_seconds(timestep)
    first, last = days
    start, end = nanoseconds(np.array([first, last + timedelta(days=1)], dtype="datetime64[D]"))
    starts = np.arange(start, end, seconds * SECOND)
    return Periods(timestep, seconds, starts, starts + seconds * SECOND)


def wanted_periods(timestep: str, days: Sequence[date]) -> list[Periods]:
    """Return the periods of `timestep` over the days, in runs of one length.

    A fixed time step gives one run. `P1M` and `P1Y` give one run for each month or year, and the
    days have to begin and end one.
    """
    if timestep not in WHOLE_PERIODS:
        return [periods(timestep, days)]
    borders = calendar_borders(timestep, days)
    return [
        Periods(timestep, int(borders[i + 1] - borders[i]) // SECOND, borders[i : i + 1], borders[i + 1 : i + 2])
        for i in range(borders.size - 1)
    ]


def input_periods(stamps: np.ndarray, timestep: str, position: str) -> tuple[np.ndarray, np.ndarray]:
    """Return the start and end of the period of each stamp; both are the stamp for an instant.

    Refused are a missing or unknown position, stamps that repeat or go back and stamps off the
    declared time step. An absent stamp is a period without data.
    """
    if position not in POSITIONS:
        raise ValueError(f"time stamp position {position!r} is not one of {', '.join(POSITIONS)}")
    length = step_seconds(timestep) * SECOND
    times = nanoseconds(stamps)
    if times.size and not np.all(times[1:] > times[:-1]):
        raise ValueError("time stamps repeat or go back")
    off = np.flatnonzero(times % length)
    if off.size:
        raise ValueError(f"time stamp {np.asarray(stamps)[off[0]]} is off the declared time step {timestep}")
    if position == INSTANT:
        return times, times
    return (times, times + length) if position == "interval_start" else (times - length, times)


def contributions(starts: np.ndarray, ends: np.ndarray, wanted: Periods) -> list[list[tuple[int, int, bool]]]:
    """Return for each wanted period the inputs in it, as (input, seconds of overlap, lies whole).

    An input whose start equals its end is a reading at an instant. It belongs to the period that
    holds its stamp, the start included and the end not, with an overlap of one reading.
    """
    instant = bool(starts.size) and bool(starts[0] == ends[0])
    lows = np.searchsorted(ends, wanted.starts, side="left" if instant else "right")
    highs = np.searchsorted(starts, wanted.ends, side="left")
    found = []
    for low, high, start, end in zip(lows, highs, wanted.starts, wanted.ends, strict=True):
        inside = []
        for index in range(low, high):
            if instant:
                inside.append((index, 1, True))
                continue
            overlap = int(min(ends[index], end) - max(starts[index], start)) // SECOND
            inside.append((index, overlap, bool(starts[index] >= start and ends[index] <= end)))
        found.append(inside)
    return found
