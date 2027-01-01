"""Apply the steps that take their time step from the configuration, and write one product.

No value is decided here: each step calls the function its registry entry names, and `calendar`
says which periods begin on a listed day.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import dask
import dask.array as da
import numpy as np
import xarray as xr

from hydro_fetch.product.container import BLOCK_BYTES, open_artifact
from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, RunContext, emit, span_days
from hydro_fetch.product.identity import Identity, MethodStep
from hydro_fetch.product.options import days_read, follow_kind, implementation, load_registry, margin_days
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.projection import read_parent
from hydro_fetch.product.record import day_of
from hydro_fetch.product.series import join_in_time
from hydro_fetch.resampling.calendar import on_days
from hydro_fetch.resampling.periods import INSTANT, wanted_periods
from hydro_fetch.resampling.reducers import held_periods
from hydro_fetch.resampling.share import ResamplingError, Sampled, in_time

__all__ = ["OWNER", "aggregate", "apply"]

OWNER = "resampling"
_SHARES = ("time_share", "area_share")
# The physical facts read for each variable, and those a parent's record may state per variable
# and that the new variables take over.
_STATED = ("units", "quantity_kind", "timestep", "time_stamp_position")
_CARRIED = ("timezone", "crs", "datum")


def apply(given: Sampled, step: MethodStep, days: Sequence[date]) -> Sampled:
    """Apply one step of resampling to one variable over the days it has to produce.

    Refused are a step of another system, a kind the step's entry does not accept, and a result
    that is not of the kind and instant or period the entry states.
    """
    registry = load_registry()
    decision = registry.decisions.get(step.decision)
    if decision is None or decision.owner != OWNER:
        raise ResamplingError(f"step {step.decision}={step.option} is not a step of {OWNER}")
    time = "instant" if given.position == INSTANT else "period"
    expected = follow_kind(step.decision, step.option, {"input": {"kind": given.kind, "time": time}})
    timestep = step.settings.get("timestep", given.timestep)
    try:
        runs = wanted_periods(timestep, days)
    except ValueError as exc:
        raise ResamplingError(f"step {step.decision}={step.option}: {exc}") from exc
    out = in_time([implementation(step)(given, wanted, **step.settings) for wanted in runs])
    made = (out.kind, "instant" if out.position == INSTANT else "period", out.timestep)
    if made != (expected.kind, expected.time, timestep):
        raise ResamplingError(
            f"step {step.decision}={step.option}: gave {made} where {(expected.kind, expected.time, timestep)} is stated"
        )
    return replace(out, steps=(*given.steps, step))


def _fact(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else value


def _read_records(parents: Sequence[str | Path]) -> list[dict[str, Any]]:
    """Return the fields of each parent's record that a step reads, decoded from their JSON text."""
    names = (*_STATED, *_CARRIED, "product_class", "retrieved_span")
    found = []
    for path in parents:
        with _READING:
            root = read_parent(path).root
        if root is None or not {*_STATED, "product_class", "retrieved_span", "step_list"} <= set(root):
            raise ResamplingError(f"{path}: its record does not tell what it holds")
        facts = {name: json.loads(root[name]) for name in names if name in root}
        identity = Identity.from_fields(root["source_list"], root["step_list"])
        facts["steps"] = identity.steps
        facts["datasets"] = {source.dataset for source in identity.sources}
        found.append(facts)
    return found


# One parent file is open at a time; see `_open` for the reason.
_READING = threading.Lock()


def _block(path: str | Path, name: str, start: int, stop: int) -> np.ndarray:
    """Read one run of time slices of a variable, and close the file again."""
    with _READING, open_artifact(path) as data:
        return data[name].isel(time=slice(start, stop)).values


def _open(path: str | Path) -> xr.Dataset:
    """Open a parent with its values lazy, in runs of time slices of about one block of bytes.

    No file is held open: netCDF 4.10 with HDF5 2.2 crashes when a file that holds text is opened
    twice while another handle on it is open. The record, in the `hf_` variables, is read apart.
    """
    with _READING, open_artifact(path) as data:
        if "time" not in data.dims:
            raise ResamplingError(f"{path}: it has no time axis")
        steps = data.sizes["time"]
        row = max(
            (v.dtype.itemsize * v.size // max(1, steps) for v in data.data_vars.values() if "time" in v.dims),
            default=1,
        )
        run = max(1, BLOCK_BYTES // max(1, row))
        coords = {name: v.variable.load() for name, v in data.coords.items() if not str(name).startswith("hf_")}
        variables = {}
        for name, v in data.data_vars.items():
            if str(name).startswith("hf_"):
                continue
            if "time" not in v.dims:
                variables[name] = v.variable.load()
                continue
            axis = v.dims.index("time")
            blocks = []
            for start in range(0, steps, run):
                length = min(run, steps - start)
                shape = (*v.shape[:axis], length, *v.shape[axis + 1 :])
                block = dask.delayed(_block, pure=True)(path, name, start, start + length)
                blocks.append(da.from_delayed(block, shape, dtype=v.dtype))
            variables[name] = xr.Variable(v.dims, da.concatenate(blocks, axis=axis), v.attrs, v.encoding)
        return xr.Dataset(variables, coords=coords, attrs=data.attrs)


def _sampled(data: xr.Dataset, name: str, records: Sequence[Mapping[str, Any]]) -> Sampled | None:
    """Return one variable of the joined parents, or None for one without a kind."""
    stated = {fact: _fact(records[0][fact], name) for fact in _STATED}
    for record in records[1:]:
        if any(_fact(record[fact], name) != value for fact, value in stated.items()):
            raise ResamplingError(f"{name}: the parents state different facts")
    if stated["quantity_kind"] == "none":
        return None
    if any(_fact(record.get("timezone"), name) != "UTC" for record in records):
        raise ResamplingError(f"{name}: periods follow UTC, and a parent states another time zone")
    if "time" not in data[name].dims:
        raise ResamplingError(f"{name}: it has a kind of quantity and no time axis")
    values = data[name].transpose("time", ...)
    shares = [
        data[f"{name}_{share}"].transpose(*values.dims) if f"{name}_{share}" in data else None for share in _SHARES
    ]
    return Sampled(
        values,
        *shares,
        kind=stated["quantity_kind"],
        unit=stated["units"],
        timestep=stated["timestep"],
        position=stated["time_stamp_position"],
        steps=tuple(step for record in records for step in record["steps"]),
    )


def _listed(
    records: Sequence[Mapping[str, Any]], opened: Sequence[xr.Dataset], lost_days: Mapping[str, Sequence[Any]]
) -> list[tuple[np.ndarray, set[date]]]:
    """Return the stamps and days of each parent that has days listed by every one of its datasets."""
    found = []
    for record, data in zip(records, opened, strict=True):
        each = [{day_of(value) for value in lost_days.get(name, ())} for name in record["datasets"]]
        days = set.intersection(*each) if each else set()
        if days:
            found.append((data["time"].values, days))
    return found


def _without_listed(given: Sampled, listed: Sequence[tuple[np.ndarray, set[date]]]) -> Sampled:
    """Return `given` without the periods that begin on a day listed for the parent that holds them."""
    if not listed:
        return given
    times = given.values["time"].values
    try:
        starts, _ = held_periods(times, given.timestep, given.position)
    except ValueError as exc:
        raise ResamplingError(str(exc)) from exc
    gone = np.zeros(times.shape, dtype=bool)
    for stamps, days in listed:
        gone |= np.isin(times, stamps) & on_days(starts, days)
    if not gone.any():
        return given
    keep = np.flatnonzero(~gone)
    return replace(
        given,
        values=given.values.isel(time=keep),
        time_share=None if given.time_share is None else given.time_share.isel(time=keep),
        area_share=None if given.area_share is None else given.area_share.isel(time=keep),
    )


def _clean(array: xr.DataArray, attrs: Mapping[str, Any]) -> xr.DataArray:
    """Return `array` with `attrs` and no physical fact as an attribute, which the record states."""
    out = array.copy(deep=False)
    facts = load_profile().fields_in("physical")
    out.attrs = {key: value for key, value in attrs.items() if key not in facts}
    out.encoding = {}
    return out


def _held_lost_days(
    lost_days: Mapping[str, Sequence[Any]], steps: Sequence[MethodStep], days: Sequence[date], held: tuple[date, date]
) -> dict[str, list[date]]:
    """Return the lost days without those read for `days` only and for no period the product holds.

    A day outside what `days` reads stays, so that `product` refuses it.
    """
    asked, read = days_read(steps, days), days_read(steps, held)
    return {
        dataset: [
            day
            for day in (day_of(value) for value in values)
            if read[0] <= day <= read[1] or not asked[0] <= day <= asked[1]
        ]
        for dataset, values in lost_days.items()
    }


def aggregate(
    parents: Sequence[str | Path],
    steps: Sequence[MethodStep],
    target: str | Path,
    *,
    format: str,
    days: Sequence[date],
    requested_extent: Mapping[str, Any],
    lost_days: Mapping[str, Sequence[Any]],
    run_context: RunContext,
    memory: int,
) -> Path:
    """Write the product that `steps` make of the `parents` over the whole `days`, and return its path.

    `days` is the first and last day of the product. `memory` is the memory of the run in
    megabytes: a result of at most a quarter of it is loaded before it is written. Every variable
    with a kind of quantity is treated and its shares follow; other variables are left out. A period
    of a parent that begins on a day listed in `lost_days` counts as absent.
    """
    if not parents or not steps:
        raise ResamplingError("a product needs a parent and a step")
    records = _read_records(parents)
    registry = load_registry()
    # The days each step has to produce: what the steps after it read.
    needed = [tuple(days)]
    for step in reversed(steps[1:]):
        needed.insert(0, margin_days(step, "input", needed[0], registry=registry))

    opened: list[xr.Dataset] = []
    try:
        for path in parents:
            opened.append(_open(path))
        joined = join_in_time(opened)
        listed = _listed(records, opened, lost_days)
        # A reading at an instant has a period, and so a day it begins on, only after this step.
        drop_before = 1 if steps[0].decision == "instant_rate_period" else 0
        results: dict[str, Sampled] = {}
        bases: dict[str, str] = {}
        variables: dict[str, xr.DataArray] = {}
        for name in map(str, joined.data_vars):
            given = _sampled(joined, name, records)
            if given is None:
                continue
            kind = given.kind
            for number, (step, span) in enumerate(zip(steps, needed, strict=True)):
                if number == drop_before:
                    given = _without_listed(given, listed)
                given = apply(given, step, span)
            if drop_before == len(steps):
                given = _without_listed(given, listed)
            results[name] = given
            bases[name] = name
            variables[name] = _clean(given.values, joined[name].attrs if given.kind == kind else {})
            for share in _SHARES:
                found = getattr(given, share)
                if found is not None:
                    made = f"{name}_{share}"
                    bases[made] = name
                    variables[made] = _clean(found, {})
        if not results:
            raise ResamplingError("no variable of the parents has a kind of quantity")

        physical: dict[str, dict[str, Any]] = {fact: {} for fact in _STATED}
        for made, name in bases.items():
            result, share = results[name], made != name
            physical["units"][made] = "1" if share else result.unit
            physical["quantity_kind"][made] = "none" if share else result.kind
            physical["timestep"][made] = result.timestep
            physical["time_stamp_position"][made] = result.position
        for fact in _CARRIED:
            # A fact stated once is carried by `product`; one stated per variable covers no share.
            if isinstance(records[0].get(fact), Mapping):
                physical[fact] = {made: records[0][fact][name] for made, name in bases.items()}

        for fact, stated in physical.items():
            if len(set(stated.values())) == 1:
                physical[fact] = next(iter(stated.values()))
        out = xr.Dataset(variables)
        if not out.sizes["time"]:
            raise ResamplingError("no period of the days holds a reading of the parents")
        # The span the product holds: a step that only states periods keeps the stamps present.
        ends = np.datetime_as_string(out["time"].values[[0, -1]], unit="s")
        extent = {**records[0]["retrieved_span"], "valid_time": [f"{stamp}Z" for stamp in ends]}
        first = next(iter(results.values()))
        held = span_days(extent, position=first.position, timestep=first.timestep)
        # A result that is not loaded gets blocks of one size, which a zarr store needs.
        loaded = out.nbytes <= memory * 10**6 // 4
        out = out.compute() if loaded else out.chunk({"time": max(out.chunksizes["time"])})
        artifact = Artifact(
            out,
            target,
            records[0]["product_class"],
            format,
            extent,
            requested_extent,
            list(variables),
            physical=physical,
        )
        # Each variable is made from the one it is named after; a share has no kind of its own.
        uses = {made: {"input": made} if made == name else {} for made, name in bases.items()}
        origin = FromParents(
            [ParentArtifact(path) for path in parents],
            tuple(replace(step, produces=tuple(variables), uses=uses) for step in steps),
            _held_lost_days(lost_days, steps, days, held),
        )
        return emit(artifact, origin=origin, run_context=run_context)
    finally:
        for data in opened:
            data.close()
