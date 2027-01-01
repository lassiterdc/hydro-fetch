"""Sum, mean, largest, smallest and the reading at the stamp, and the value of the one period.

The first five are options of `temporal_reducer`, and `within_period` is one of `time_axis`.
All go through the input periods of each new period in the order of time and make one addition
or comparison for each, on 64-bit arrays. One cell alone therefore gets the same bits as inside a
large area. A new period is measured for the part of each input period that falls in it, times the
share of time of that input. A value that a border cuts counts only where it may be divided.
Months and years, as input or as new periods, have their lengths from the calendar.

The result is lazy: one block is one new period, or the new periods of one UTC hour when they are
shorter, and a block reads a few input slices at a time. With `within_period` each new period is a
block of its own.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby

import dask
import dask.array as da
import numpy as np
import xarray as xr

from hydro_fetch.markers import replaces
from hydro_fetch.product.container import BLOCK_BYTES
from hydro_fetch.product.options import WHOLE_PERIODS, load_registry
from hydro_fetch.resampling.periods import (
    INSTANT,
    POSITIONS,
    SECOND,
    Periods,
    contributions,
    input_periods,
    nanoseconds,
    step_seconds,
)
from hydro_fetch.resampling.share import TOLERANCE, ResamplingError, Sampled, divisible

__all__ = ["held_periods", "largest", "mean", "reading", "smallest", "total", "within_period"]

_HOUR = 3600
_PERIOD_START = "interval_start"
_CALENDAR_UNITS = {"P1M": "M", "P1Y": "Y"}


def _marks(times: np.ndarray, unit: str) -> np.ndarray:
    """Return the month (`M`) or year (`Y`) that each time in nanoseconds lies in."""
    return times.astype("datetime64[ns]").astype(f"datetime64[{unit}]")


def held_periods(stamps: np.ndarray, timestep: str, position: str) -> tuple[np.ndarray, np.ndarray]:
    """Return the start and end of the period of each stamp, as `periods.input_periods` does.

    Months and years are taken from the calendar, and their stamps stand at the start of one.
    """
    if timestep not in WHOLE_PERIODS:
        return input_periods(stamps, timestep, position)
    if position not in POSITIONS:
        raise ValueError(f"time stamp position {position!r} is not one of {', '.join(POSITIONS)}")
    times = nanoseconds(stamps)
    if times.size and not np.all(times[1:] > times[:-1]):
        raise ValueError("time stamps repeat or go back")
    marks = _marks(times, _CALENDAR_UNITS[timestep])
    off = np.flatnonzero(nanoseconds(marks) != times)
    if off.size:
        raise ValueError(f"time stamp {np.asarray(stamps)[off[0]]} is off the declared time step {timestep}")
    if position == INSTANT:
        return times, times
    if position == _PERIOD_START:
        return times, nanoseconds(marks + 1)
    return nanoseconds(marks - 1), times


def _readings(wanted: Periods, timestep: str) -> np.ndarray:
    """Return how many readings of `timestep` each new period expects."""
    if timestep not in WHOLE_PERIODS:
        step = step_seconds(timestep) * SECOND
        return (-(-wanted.ends // step) + (-wanted.starts // step)).astype("float64")

    def next_mark(times: np.ndarray) -> np.ndarray:
        marks = _marks(times, _CALENDAR_UNITS[timestep])
        return marks + (nanoseconds(marks) < times)

    return (next_mark(wanted.ends) - next_mark(wanted.starts)).astype("int64").astype("float64")


@dataclass(frozen=True)
class _Rule:
    """How one reducer joins the values of a block; plain data, so that a task can hold it."""

    how: str  # sum, mean, max, min, reading or keep
    amount: bool  # the input values are amounts
    instant: bool  # the input values are readings at instants
    smallest_share: float
    steps: tuple


def _start(rule: _Rule, shape: tuple[int, ...], area: bool) -> tuple:
    """Return the empty sums of a block: the value, what was measured and the area measured."""
    initial = {"max": -np.inf, "min": np.inf, "reading": np.nan, "keep": np.nan}.get(rule.how, 0.0)
    return np.full(shape, initial), np.zeros(shape), np.zeros(shape) if area else None


def _add(state: tuple, rule: _Rule, values, time_share, area_share, overlaps, lengths) -> tuple:
    """Add a run of input slices, in the order of time, to the sums of a block.

    `overlaps` holds, for each slice, the periods of the block it falls in, as (period, seconds of
    overlap, lies whole), and `lengths` the seconds of its own period, or 1 for a reading.
    """
    acc, measured, area = state
    for index, inside in enumerate(overlaps):
        value = np.asarray(values[index], dtype="float64")
        covered = None if time_share is None else np.asarray(time_share[index], dtype="float64")
        ground = None if area_share is None else np.asarray(area_share[index], dtype="float64")
        valid = np.isfinite(value)
        length = lengths[index]
        whole_part = length if covered is None else length * covered
        for period, overlap, whole in inside:
            if whole:
                used = np.where(valid, whole_part, 0.0)
            else:
                usable = valid & divisible("time", covered, ground, rule.steps)
                used = np.where(usable, float(overlap), 0.0)
            hit = used > 0
            if rule.how in ("max", "min"):
                pick = np.maximum if rule.how == "max" else np.minimum
                acc[period] = np.where(hit, pick(acc[period], value), acc[period])
            elif rule.how in ("reading", "keep"):
                acc[period] = np.where(hit, value, acc[period])
            elif rule.amount:
                part = value if whole else value * (overlap / length)
                acc[period] += np.where(hit, part, 0.0)
            else:
                acc[period] += np.where(hit, value * used, 0.0)
            measured[period] += used
            if area is not None:
                area[period] += np.where(hit, ground * used, 0.0)
    return acc, measured, area


def _finish(state: tuple, rule: _Rule, whole: np.ndarray) -> tuple:
    """Return the values, shares of time and shares of area of a block.

    `whole` is the length of each new period, in seconds or in readings expected.
    """
    acc, measured, area = state
    whole = whole.reshape((-1,) + (1,) * (measured.ndim - 1))
    with np.errstate(invalid="ignore", divide="ignore"):
        share = np.where(whole > 0, np.minimum(measured / whole, 1.0), 0.0)
        if rule.how == "sum" and not rule.amount:
            out = acc / _HOUR
        elif rule.how == "mean":
            out = acc / (measured / _HOUR) if rule.amount else acc / measured
        else:
            out = acc
        kept = (measured > 0) & (share >= rule.smallest_share - TOLERANCE)
        values = np.where(kept, out, np.nan)
        if area is not None:
            area = np.where(measured > 0, area / measured, 0.0)
    return values, share, area


def _lazy(array: xr.DataArray) -> da.Array:
    if isinstance(array.data, da.Array):
        return array.data
    row = max(1, array.dtype.itemsize * int(np.prod(array.shape[1:])))
    return da.from_array(np.asarray(array.data), chunks=(max(1, BLOCK_BYTES // row),) + array.shape[1:])


def _reduce(
    given: Sampled,
    wanted: Periods,
    smallest_share: float,
    how: str,
    kind: str,
    unit: str,
    position: str,
    *,
    one_value: bool = False,
) -> Sampled:
    instant = given.position == INSTANT
    try:
        starts, ends = held_periods(given.values["time"].values, given.timestep, given.position)
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc
    overlaps = contributions(starts, ends, wanted)
    at_stamp = how == "reading" or (how == "keep" and instant)
    if one_value and not instant:
        if any(len(inside) > 1 for inside in overlaps):
            raise ResamplingError(f"within_period: a period of {wanted.timestep} takes from several values")
        if kind == "level" and any(
            overlap * SECOND < ends[index] - starts[index] for inside in overlaps for index, overlap, _ in inside
        ):
            raise ResamplingError("within_period: a level is not held over a shorter period")
    if at_stamp:
        overlaps = [
            [item for item in inside if starts[item[0]] == start]
            for inside, start in zip(overlaps, wanted.starts, strict=True)
        ]
        whole = np.ones(len(wanted.starts))
    elif instant:
        whole = _readings(wanted, given.timestep)
    else:
        whole = np.full(len(wanted.starts), float(wanted.seconds))
    lengths = [1] * starts.size if instant else ((ends - starts) // SECOND).tolist()
    rule = _Rule(how, given.kind == "amount", instant, float(smallest_share), given.steps)

    values = _lazy(given.values)
    time_share = None if given.time_share is None else _lazy(given.time_share)
    area_share = None if given.area_share is None else _lazy(given.area_share)
    space = values.shape[1:]
    run = max(values.chunks[0], default=1)

    blocks = ([], [], [])
    # A period that takes one value is a block of its own, so that it holds no other slice.
    block_of = np.arange(len(wanted.starts)) if one_value else wanted.starts // (max(wanted.seconds, _HOUR) * SECOND)
    for _, group in groupby(range(len(wanted.starts)), key=block_of.__getitem__):
        members = list(group)
        per_input: dict[int, list[tuple[int, int, bool]]] = {}
        for local, period in enumerate(members):
            for index, overlap, lies_whole in overlaps[period]:
                per_input.setdefault(index, []).append((local, overlap, lies_whole))
        shape = (len(members), *space)
        state = dask.delayed(_start)(rule, shape, area_share is not None)
        if per_input:
            first, stop = min(per_input), max(per_input) + 1
            for low in range(first, stop, run):
                high = min(low + run, stop)
                state = dask.delayed(_add)(
                    state,
                    rule,
                    values[low:high],
                    None if time_share is None else time_share[low:high],
                    None if area_share is None else area_share[low:high],
                    [per_input.get(index, []) for index in range(low, high)],
                    lengths[low:high],
                )
        finished = dask.delayed(_finish, nout=3)(state, rule, whole[members])
        for part, found in zip(finished, blocks, strict=True):
            found.append(da.from_delayed(part, shape, dtype="float64"))

    coords = {name: coord for name, coord in given.values.coords.items() if "time" not in coord.dims}
    coords["time"] = wanted.starts.astype("datetime64[ns]")
    time_attrs = given.values["time"].attrs

    def array(parts: list[da.Array]) -> xr.DataArray:
        out = xr.DataArray(da.concatenate(parts), coords=coords, dims=given.values.dims)
        out["time"].attrs = dict(time_attrs)
        return out

    return replace(
        given,
        values=array(blocks[0]),
        time_share=array(blocks[1]),
        area_share=None if area_share is None else array(blocks[2]),
        kind=kind,
        unit=unit,
        timestep=wanted.timestep,
        position=position,
    )


def _refuse(name: str, given: Sampled) -> ResamplingError:
    time = "an instant" if given.position == INSTANT else "a period"
    return ResamplingError(f"{name} does not accept a {given.kind} at {time}")


def _registry_unit(name: str, given: Sampled, kind: str) -> str:
    units = load_registry().units
    if given.unit != units[given.kind]:
        raise ResamplingError(f"{name} takes a {given.kind} in {units[given.kind]!r} only, not in {given.unit!r}")
    return units[kind]


@replaces("hydro_fetch.resampling.legacy:sum_scaled_up", pair_id="total-scaled-up")
def total(given: Sampled, wanted: Periods, *, timestep: str, smallest_share: float) -> Sampled:
    """Add up the amount measured in each new period: rates times their time, or amounts."""
    if given.position == INSTANT or given.kind not in ("rate", "amount"):
        raise _refuse("sum", given)
    unit = _registry_unit("sum", given, "amount")
    return _reduce(given, wanted, smallest_share, "sum", "amount", unit, _PERIOD_START)


def mean(given: Sampled, wanted: Periods, *, timestep: str, smallest_share: float) -> Sampled:
    """Take the mean over the time measured in each new period; of readings, each counts the same."""
    if given.position == INSTANT and given.kind != "level":
        raise _refuse("mean", given)
    kind = "level" if given.kind == "level" else "rate"
    unit = _registry_unit("mean", given, kind)
    return _reduce(given, wanted, smallest_share, "mean", kind, unit, _PERIOD_START)


def _extreme(name: str, how: str, given: Sampled, wanted: Periods, smallest_share: float) -> Sampled:
    if given.kind != "level" and (given.kind != "rate" or given.position == INSTANT):
        raise _refuse(name, given)
    return _reduce(given, wanted, smallest_share, how, given.kind, given.unit, _PERIOD_START)


def largest(given: Sampled, wanted: Periods, *, timestep: str, smallest_share: float) -> Sampled:
    """Take the largest rate or level in each new period."""
    return _extreme("max", "max", given, wanted, smallest_share)


def smallest(given: Sampled, wanted: Periods, *, timestep: str, smallest_share: float) -> Sampled:
    """Take the smallest rate or level in each new period."""
    return _extreme("min", "min", given, wanted, smallest_share)


def within_period(given: Sampled, wanted: Periods, *, timestep: str, smallest_share: float) -> Sampled:
    """Give each new period the value of the one period it lies in.

    A rate keeps its value and an amount is divided in proportion, where the value may be
    divided. Readings at instants are taken at the wanted stamps as they are.
    """
    if given.position == INSTANT:
        return _reduce(given, wanted, smallest_share, "keep", given.kind, given.unit, INSTANT, one_value=True)
    how = "sum" if given.kind == "amount" else "keep"
    return _reduce(given, wanted, smallest_share, how, given.kind, given.unit, _PERIOD_START, one_value=True)


def reading(given: Sampled, wanted: Periods, *, timestep: str, smallest_share: float) -> Sampled:
    """Take the reading exactly at the start of each new period."""
    if given.kind != "level" or given.position != INSTANT:
        raise _refuse("instantaneous", given)
    return _reduce(given, wanted, smallest_share, "reading", given.kind, given.unit, INSTANT)
