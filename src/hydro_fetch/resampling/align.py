"""Bring one variable onto the time axis, and onto the grid, of a second product.

Which operation the two time axes need is decided by `query.results.time_operation`, the rule
`query` uses before a download. No value is decided here: each step calls the function its
registry entry names, and nothing is written.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import WHOLE_PERIODS, follow_kind, implementation, resolve
from hydro_fetch.query.results import REDUCE, TimeAxis, time_operation
from hydro_fetch.resampling.grids import Window, same_crs
from hydro_fetch.resampling.periods import INSTANT, Periods, step_seconds, wanted_periods
from hydro_fetch.resampling.reducers import held_periods
from hydro_fetch.resampling.share import ResamplingError, Sampled
from hydro_fetch.resampling.share import in_time as join_runs

__all__ = ["Axis", "align"]


@dataclass(frozen=True)
class Axis:
    """The grid and time axis of a second product.

    `stamps`, `timestep` and `position` state its time axis. `grid` is its declared grid, or
    None for stations. `x` and `y` are the coordinates of the cells wanted of that grid, and
    None means all of them.
    """

    grid: Grid | None
    stamps: np.ndarray
    timestep: str
    position: str
    x: np.ndarray | None = None
    y: np.ndarray | None = None


def _time_axis(stamps: np.ndarray, timestep: str, position: str) -> TimeAxis:
    """Return what the rule of two time axes knows of one of them."""
    if not len(stamps):
        raise ResamplingError("a time axis holds no stamp")
    first = pd.Timestamp(stamps[0]).to_pydatetime()
    if position == "interval_end":
        # Months and years are compared from the calendar, whatever day their first stamp is on.
        with contextlib.suppress(ValueError):
            first -= pd.Timedelta(seconds=step_seconds(timestep)).to_pytimedelta()
    return TimeAxis(timestep, "instant" if position == INSTANT else "period", first)


def _bounds(stamps: np.ndarray, timestep: str, position: str) -> tuple[np.ndarray, np.ndarray]:
    try:
        return held_periods(stamps, timestep, position)
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc


def _wanted(onto: Axis) -> list[Periods]:
    """Return the periods, or the instants, that the second product asks for, in runs of one length."""
    starts, ends = _bounds(onto.stamps, onto.timestep, onto.position)
    # An instant takes the reading at its stamp, which a period of one nanosecond holds.
    if onto.position == INSTANT:
        # A reading has no length, so that of a month or year is not asked for.
        seconds = 0 if onto.timestep in WHOLE_PERIODS else step_seconds(onto.timestep)
        return [Periods(onto.timestep, seconds, starts, starts + 1)]
    if onto.timestep not in WHOLE_PERIODS:
        return [Periods(onto.timestep, step_seconds(onto.timestep), starts, ends)]
    # A month or year has its own length, so each is a run; stamps may leave some out.
    days = np.stack([starts, ends - 1], axis=1).astype("datetime64[ns]").astype("datetime64[D]").tolist()
    return [run for first_and_last in days for run in wanted_periods(onto.timestep, first_and_last)]


def _same_step(first: str, second: str) -> bool:
    try:
        return first == second or step_seconds(first) == step_seconds(second)
    except ValueError:
        return False


def _is_shorter(given: Sampled, wanted: list[Periods], timestep: str) -> bool:
    """Whether the wanted periods, of `timestep`, are shorter than those of the values."""
    # Months differ in length, so one step at both ends is never shorter.
    if given.position == INSTANT or wanted[0].ends[0] - wanted[0].starts[0] == 1 or given.timestep == timestep:
        return False
    starts, ends = _bounds(given.values["time"].values, given.timestep, given.position)
    return min(int((run.ends - run.starts).min()) for run in wanted) < int((ends - starts).min())


def align(
    given: Sampled,
    onto: Axis,
    *,
    method: MethodStep | None = None,
    reducer: MethodStep | None = None,
    smallest_share: float | None = None,
) -> Sampled:
    """Return `given` on the time axis of `onto`, and on its grid when `method` is given.

    `reducer` makes the periods that take from several values. Without a reducer the caller
    gives `smallest_share`, the smallest share of time a period needs; with one it is the
    reducer's own setting. The steps made are added to `steps` in the order they ran.
    """
    for step, decision in ((method, "spatial_method"), (reducer, "temporal_reducer")):
        if step is not None and step.decision != decision:
            raise ResamplingError(f"step {step.decision}={step.option} is not a step of {decision}")
    if reducer is None:
        if smallest_share is None:
            raise ResamplingError("without a reducer the smallest share has to be given")
        if not 0 <= smallest_share <= 1:
            raise ResamplingError(f"the smallest share must be from 0 to 1, not {smallest_share}")
        share = float(smallest_share)
    else:
        if smallest_share is not None:
            raise ResamplingError("the reducer states the smallest share; do not give a second one")
        if "smallest_share" not in reducer.settings:
            raise ResamplingError(f"{reducer.decision}={reducer.option} takes no smallest share, so it cannot align")
        share = reducer.settings["smallest_share"]
        if not _same_step(reducer.settings["timestep"], onto.timestep):
            raise ResamplingError(
                f"the reducer gives {reducer.settings['timestep']}, and the wanted axis has {onto.timestep}"
            )
    if method is None:
        source, target = given.grid, onto.grid
        if (source is None) != (target is None) or (
            source is not None and not (same_crs(source.crs, target.crs) and replace(source, crs=target.crs) == target)
        ):
            raise ResamplingError("two different grids need a spatial method")
    elif given.grid is None or onto.grid is None:
        raise ResamplingError("a spatial method needs the grid of both")

    time = "instant" if given.position == INSTANT else "period"
    reduced_kind = None
    if reducer is not None:

        def reduced_kind() -> str:
            facts = {"input": {"kind": given.kind, "time": time}}
            return follow_kind(reducer.decision, reducer.option, facts).kind

    try:
        operation = time_operation(
            _time_axis(given.values["time"].values, given.timestep, given.position),
            _time_axis(onto.stamps, onto.timestep, onto.position),
            kind=given.kind,
            reduced_kind=reduced_kind,
            name="the wanted axis",
        )
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc
    wanted = _wanted(onto)
    if operation == REDUCE:
        time_step = reducer
        # `query` refuses this pair too: readings beside values over periods.
        facts = {"input": {"kind": given.kind, "time": time}}
        if onto.position != INSTANT and follow_kind(reducer.decision, reducer.option, facts).time == "instant":
            raise ResamplingError(f"{reducer.option} gives readings at instants, and the wanted axis holds periods")
    else:
        time_step = resolve("time_axis", "within_period", {"timestep": onto.timestep, "smallest_share": share})

    def in_time(current: Sampled) -> Sampled:
        step = implementation(time_step)
        out = join_runs([step(current, run, **time_step.settings) for run in wanted])
        if out.position != INSTANT:
            stamps = ("time", np.asarray(onto.stamps), current.values["time"].attrs)
            out = replace(
                out,
                values=out.values.assign_coords(time=stamps),
                time_share=None if out.time_share is None else out.time_share.assign_coords(time=stamps),
                area_share=None if out.area_share is None else out.area_share.assign_coords(time=stamps),
                position=onto.position,
            )
        return replace(out, steps=(*current.steps, time_step))

    def in_area(current: Sampled) -> Sampled:
        if method is None:
            return current
        out = implementation(method)(current, Window(onto.grid, onto.x, onto.y), **method.settings)
        return replace(out, steps=(*current.steps, method))

    # Periods are made longer before the grid and shorter after it, so fewer slices are regridded.
    if _is_shorter(given, wanted, onto.timestep):
        return in_time(in_area(given))
    return in_area(in_time(given))
