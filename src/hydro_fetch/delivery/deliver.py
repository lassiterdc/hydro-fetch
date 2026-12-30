"""Deliver a canonical product in the form a consumer's model reads.

One entry point, ``deliver``, reads the product and its record, runs the form's own check, treats
missing readings, converts units, sets the clock and shortens names where the form asks, and
writes the artifact through ``emit``. A form states its own facts in the module of its writer
(``FORMS`` in the module the profile names), so a new form is one profile entry and one module.
A refusal raises ``DeliveryError`` and leaves nothing on disk.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.delivery.changes import FEATURE, TIME, DeliveryError, apply, spans
from hydro_fetch.delivery.form import Form
from hydro_fetch.product.container import FIELD_PREFIX, RECORD_NAME, ContainerError, open_artifact
from hydro_fetch.product.emit import Artifact, EmitError, FromParents, ParentArtifact, emit, span_days
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import OptionRefused
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import RecordError, day_of

__all__ = ["DeliveryError", "deliver", "load"]

_OFFSET = re.compile(r"^[+-](?:[01]\d|2[0-3]):[0-5]\d$")
_DURATION = re.compile(
    r"^P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:(?P<time>T)(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)


def deliver(
    product: str | Path,
    form: str,
    target: str | Path,
    settings: Mapping[str, Any],
    *,
    run_context: Any,
    product_class: str = "time_series",
) -> Path:
    """Deliver the product at `product` in `form` to `target` and return the written path.

    `settings` is the request mapping: `units` and `clock` in every form, the form's own keys, and
    for a form whose reader fills gaps itself `run_period` and the treatments `missing_inside` and
    `missing_ends`. All missing and all unknown keys are named in one refusal, before the product
    is opened. A refusal raises `DeliveryError` and leaves nothing on disk.
    """
    if not isinstance(settings, Mapping):
        raise DeliveryError("settings: must be a mapping of the request's keys")
    form_spec = _form_spec(form)
    _check_keys(form_spec, settings)
    data, fields = load(product)
    if form_spec.check is not None:
        form_spec.check(data, fields, settings)

    fills_gaps = form_spec.fills_gaps
    if fills_gaps:
        _refuse_dry(settings)
    clock = _clock(settings["clock"])
    period = _run_period(settings["run_period"], clock) if fills_gaps else None
    steps: list[MethodStep] = []
    if period is not None:
        expected = _expected_times(data.indexes[TIME], _time_step(fields), period)
        data = data.reindex({TIME: expected})
        for key, decision in (
            ("missing_inside", "delivery_missing_inside"),
            ("missing_ends", "delivery_missing_ends"),
        ):
            selection = settings.get(key)
            if selection is None:
                continue
            if not isinstance(selection, str):
                raise DeliveryError(f"{key} {selection!r}: not a named treatment")
            changed, treated = _apply(data, decision, selection)
            if treated.settings.get("times"):
                data = changed
                steps.append(treated)
        _check_missing(data)

    data, unit_step = _apply(data, "delivery_units", "linear", {"target": settings["units"]})
    steps.append(unit_step)
    data, clock_step = _apply(data, "delivery_clock", "zone", {"clock": clock})
    if period is not None:
        clock_step = replace(
            clock_step,
            settings={**clock_step.settings, "run_period": [_iso(stamp) for stamp in period]},
        )
    steps.append(clock_step)
    record_timezone = clock
    if form_spec.fixed_offset:
        record_timezone = _fixed_timezone(data, period, clock)
    if form_spec.name_length is not None:
        data, name_step = _apply(data, "delivery_names", "shorten", {"length": form_spec.name_length})
        steps.append(name_step)

    artifact = _artifact(
        data,
        fields,
        form=form,
        product_class=product_class,
        target=target,
        units=str(settings["units"]),
        record_timezone=record_timezone,
        steps=steps,
    )
    try:
        return emit(
            artifact,
            origin=FromParents([ParentArtifact(Path(product))], steps, _lost_days_in_span(fields)),
            run_context=run_context,
        )
    except EmitError as exc:
        raise DeliveryError(str(exc)) from exc


def load(product: str | Path) -> tuple[xr.Dataset, dict[str, Any]]:
    """Read the record fields inside the artifact at `product` and its data.

    The dataset returned has the dimensions `time` and `feature`, the identifiers of
    `feature_id` on the feature dimension and the unit of each data variable in its attributes.
    Every other coordinate beside the time and the features is a mark and is kept as a coordinate,
    never as a measured variable.
    """
    path = Path(product)
    try:
        with open_artifact(path) as opened:
            raw = opened.load()
    except ContainerError as exc:
        raise DeliveryError(f"{product}: cannot read the product: {exc}") from exc

    fields: dict[str, Any] = {}
    for name in raw.coords:
        text = str(name)
        if not text.startswith(FIELD_PREFIX) or text == RECORD_NAME:
            continue
        try:
            fields[text[len(FIELD_PREFIX) :]] = json.loads(raw[name].values.item())
        except (TypeError, ValueError) as exc:
            raise DeliveryError(f"{product}: the record field {text} is not JSON: {exc}") from exc
    data = raw.drop_vars([str(name) for name in raw.coords if str(name).startswith(FIELD_PREFIX)])

    timed = [dim for dim in data.dims if dim in data.indexes and isinstance(data.indexes[dim], pd.DatetimeIndex)]
    if len(timed) != 1:
        raise DeliveryError(f"{product}: the time axis is the one dimension with a time index, found {len(timed)}")
    time_dim = str(timed[0])
    timezone = fields.get("timezone")
    zones = list(timezone.values()) if isinstance(timezone, Mapping) else [timezone]
    if not zones or any(zone != "UTC" for zone in zones):
        raise DeliveryError(f"{product}: timezone {timezone!r}: the product is not in UTC")
    index = data.indexes[time_dim]
    if len(index) == 0:
        raise DeliveryError(f"{product}: the product holds no time stamp")
    if not index.is_monotonic_increasing or not index.is_unique:
        raise DeliveryError(f"{product}: the time stamps do not increase")

    raw_ids = fields.get("feature_id")
    if raw_ids is None:
        raise DeliveryError(f"{product}: feature_id: a product without feature identifiers, such as a grid, is refused")
    if isinstance(raw_ids, str):
        ids = [raw_ids]
    elif isinstance(raw_ids, list | tuple):
        ids = [str(value) for value in raw_ids]
    else:
        raise DeliveryError(f"{product}: feature_id {raw_ids!r}: must be one name or a list of names")
    others = [str(dim) for dim in data.dims if str(dim) != time_dim]
    if len(others) > 1:
        raise DeliveryError(f"{product}: dimensions {others}: at most one other dimension stands for the features")
    count = int(data.sizes[others[0]]) if others else 1
    if len(ids) != count:
        raise DeliveryError(f"{product}: feature_id names {len(ids)} feature(s) for {count}")
    if not ids:
        raise DeliveryError(f"{product}: feature_id names no feature")
    if len(set(ids)) != len(ids):
        raise DeliveryError(f"{product}: feature_id repeats a name: {ids}")

    renames: dict[str, str] = {}
    if time_dim != TIME:
        renames[time_dim] = TIME
    if others:
        if others[0] != FEATURE:
            renames[others[0]] = FEATURE
        if renames:
            data = data.rename(renames)
    else:
        data = data.expand_dims(FEATURE)
    data = data.assign_coords({FEATURE: ids})

    units = fields.get("units")
    for name in list(data.data_vars):
        variable = data[str(name)]
        if set(map(str, variable.dims)) != {TIME, FEATURE}:
            raise DeliveryError(f"{path}: {name}: must have the dimensions {TIME} and {FEATURE}")
        unit = units.get(str(name)) if isinstance(units, Mapping) else units
        if not isinstance(unit, str) or not unit:
            raise DeliveryError(f"{path}: {name}: the record states no unit")
        transposed = variable.transpose(TIME, FEATURE)
        transposed.attrs = {"units": unit}
        data[str(name)] = transposed
    return data, fields


def _one_fact(value: Any) -> Any:
    """Return the one value of a fact stated per variable, or None when it is mixed."""
    if isinstance(value, Mapping):
        values = set(value.values())
        return next(iter(values)) if len(values) == 1 else None
    return value


def _lost_days_in_span(fields: Mapping[str, Any]) -> dict[str, list[str]]:
    """Return the lost days the product's record states that lie in its own retrieved span.

    A day outside the span was read for the product and not for the delivery, and the check of
    the delivery write would refuse it.
    """
    raw = fields.get("lost_days")
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise DeliveryError("lost_days: the product's record states no list of lost days")
    span = fields.get("retrieved_span")
    if not isinstance(span, Mapping):
        raise DeliveryError("the product's record states no readable retrieved span")
    days = span_days(
        span,
        position=_one_fact(fields.get("time_stamp_position")),
        timestep=_one_fact(fields.get("timestep")),
    )
    stated: dict[str, list[str]] = {}
    for entry in raw:
        if not isinstance(entry, Mapping) or "dataset" not in entry or "day" not in entry:
            raise DeliveryError(f"lost_days: {entry!r} names no dataset and day")
        dataset, text = entry["dataset"], entry["day"]
        if not isinstance(dataset, str) or not dataset:
            raise DeliveryError(f"lost_days: {dataset!r} is not a dataset name")
        try:
            day = day_of(text, f"lost_days: {dataset}")
        except RecordError as exc:
            raise DeliveryError(str(exc)) from exc
        if days is None or not (days[0] <= day <= days[1]):
            continue
        stated.setdefault(dataset, []).append(day.isoformat())
    return stated


def _form_spec(form: Any) -> Form:
    """Return the form's own facts, found in the module of the profile's writer entry."""
    if not isinstance(form, str) or not form:
        raise DeliveryError(f"form {form!r}: not a named form")
    entry = load_profile().formats.get(form)
    if entry is None:
        raise DeliveryError(f"form {form!r}: not a format of the profile")
    module_name = entry.writer.split(":", 1)[0]
    forms = getattr(import_module(module_name), "FORMS", None)
    if not isinstance(forms, Mapping) or form not in forms:
        raise DeliveryError(f"form {form!r}: the module {module_name} of its writer holds no FORMS entry")
    return forms[form]


def _check_keys(form_spec: Form, settings: Mapping[str, Any]) -> None:
    """Refuse every missing and every unknown key of the request in one message."""
    required = ["units", "clock"]
    if form_spec.fills_gaps:
        required.append("run_period")
    required.extend(form_spec.settings)
    required = list(dict.fromkeys(required))
    optional = ("missing_inside", "missing_ends") if form_spec.fills_gaps else ()
    missing = [name for name in required if settings.get(name) is None]
    unknown = sorted(name for name in settings if name not in required and name not in optional)
    if missing or unknown:
        parts = []
        if missing:
            parts.append("missing " + ", ".join(missing))
        if unknown:
            parts.append("unknown " + ", ".join(map(str, unknown)))
        raise DeliveryError("settings: " + "; ".join(parts))


def _refuse_dry(settings: Mapping[str, Any]) -> None:
    """Refuse `dry` for a water level, where zero is a real elevation."""
    if settings.get("use") != "water_level":
        return
    for key in ("missing_inside", "missing_ends"):
        if settings.get(key) == "dry":
            raise DeliveryError(f"{key}: dry does not suit a water level, because zero is a real elevation")


def _clock(clock: Any) -> str:
    """Return `clock` when it is a zone name or an offset, or refuse it."""
    if isinstance(clock, str) and _OFFSET.fullmatch(clock):
        return clock
    if isinstance(clock, str) and clock:
        try:
            ZoneInfo(clock)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise DeliveryError(f"clock {clock!r}: not a zone name or an offset") from exc
        return clock
    raise DeliveryError(f"clock {clock!r}: not a zone name or an offset")


def _iso(stamp: Any) -> str:
    """Return a naive UTC stamp as ISO 8601 with a trailing `Z`."""
    return pd.Timestamp(stamp).isoformat() + "Z"


def _run_period(value: Any, clock: str) -> pd.DatetimeIndex:
    """Return the run period as two UTC stamps, read from two local times on `clock`."""
    if isinstance(value, str | bytes) or not isinstance(value, Sequence) or len(value) != 2:
        raise DeliveryError(f"run_period {value!r}: must be two times on clock {clock!r}")
    stamps = []
    for item in value:
        if item is None or isinstance(item, bool | int | float):
            raise DeliveryError(f"run_period {item!r}: not a time")
        try:
            stamp = pd.Timestamp(item)
        except (TypeError, ValueError) as exc:
            raise DeliveryError(f"run_period {item!r}: not a time: {exc}") from exc
        if stamp.tzinfo is not None:
            raise DeliveryError(f"run_period {item!r}: a time of run_period carries no offset")
        try:
            local = stamp.tz_localize(clock, ambiguous="raise", nonexistent="raise")
        except (TypeError, ValueError, LookupError) as exc:
            raise DeliveryError(f"run_period {item!r}: not a valid time on clock {clock!r}: {exc}") from exc
        try:
            stamps.append(local.tz_convert("UTC").tz_localize(None).as_unit("ns"))
        except (TypeError, ValueError, LookupError, OverflowError) as exc:
            raise DeliveryError(f"run_period {item!r}: not a time in the supported range: {exc}") from exc
    start, end = stamps
    if not start < end:
        raise DeliveryError(f"run_period {value!r}: the end must come after the start")
    return pd.DatetimeIndex(stamps)


def _time_step(fields: Mapping[str, Any]) -> pd.Timedelta:
    """Return the product's one time step, reducing a fact stated per variable, or refuse it."""
    value = fields.get("timestep")
    if isinstance(value, Mapping):
        if not value:
            raise DeliveryError("timestep: the product's record states none")
        if len({repr(item) for item in value.values()}) != 1:
            names = ", ".join(map(str, value))
            raise DeliveryError(f"timestep: the variables {names} state different time steps: {value!r}")
        value = next(iter(value.values()))
    return _fixed_step(value)


def _fixed_step(value: Any) -> pd.Timedelta:
    """Return the product's time step as a fixed-length duration, or refuse it."""
    if not isinstance(value, str):
        raise DeliveryError(f"timestep {value!r}: not a fixed-length duration")
    text = value.strip()
    match = _DURATION.fullmatch(text)
    parts = {} if match is None else {name: part for name, part in match.groupdict().items() if part and name != "time"}
    timed = match is not None and match.group("time") is not None
    if not parts or (timed and not (parts.get("hours") or parts.get("minutes") or parts.get("seconds"))):
        raise DeliveryError(f"timestep {value!r}: not a fixed-length duration")
    try:
        step = pd.Timedelta(
            weeks=int(parts.get("weeks", 0)),
            days=int(parts.get("days", 0)),
            hours=int(parts.get("hours", 0)),
            minutes=int(parts.get("minutes", 0)),
            seconds=float(parts.get("seconds", 0)),
        )
    except (OverflowError, ValueError) as exc:
        raise DeliveryError(f"timestep {value!r}: not a fixed-length duration: {exc}") from exc
    if step <= pd.Timedelta(0):
        raise DeliveryError(f"timestep {value!r}: not a positive duration")
    return step


def _expected_times(index: pd.DatetimeIndex, step: pd.Timedelta, period: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Return every expected time: the product's stamps, continued by its step to the run's ends."""
    if bool(((index - index[0]) % step != pd.Timedelta(0)).any()):
        raise DeliveryError("timestep: a product stamp does not lie on the time step")
    base, last = index[0], index[-1]
    try:
        period = period.as_unit(index.unit)
        start = min(base, period[0])
        end = max(last, period[1])
        first = base - ((base - start) // step) * step
        count = int((end - first) // step)
        grid = pd.date_range(first, periods=count + 1, freq=step)
        outside = period[(period < base) | (period > last)]
        return grid.union(outside).sort_values()
    except (OverflowError, ValueError) as exc:
        raise DeliveryError(
            f"run_period {period[0]} .. {period[1]}: cannot be laid out on the time step: {exc}"
        ) from exc


def _check_missing(data: xr.Dataset) -> None:
    """Refuse every reading still missing after the treatments, naming what is missing and where."""
    index = data.indexes[TIME]
    features = [str(value) for value in data[FEATURE].values]
    problems: list[str] = []
    for name in map(str, data.data_vars):
        values = np.asarray(data[name].transpose(TIME, FEATURE).values, dtype="float64")
        for position, feature in enumerate(features):
            missing = np.isnan(values[:, position])
            if not missing.any():
                continue
            readings = np.flatnonzero(~missing)
            if readings.size == 0:
                problems.append(
                    f"{name} at feature {feature!r}: no reading at any time {spans(missing, index)}; "
                    "missing_inside and missing_ends cannot fill a series without a reading"
                )
                continue
            inside = missing.copy()
            inside[: readings[0]] = False
            inside[readings[-1] + 1 :] = False
            if inside.any():
                problems.append(
                    f"{name} at feature {feature!r}: missing inside at {spans(inside, index)}; set missing_inside"
                )
            ends = missing & ~inside
            if ends.any():
                problems.append(
                    f"{name} at feature {feature!r}: missing at the ends at {spans(ends, index)}; set missing_ends"
                )
    if problems:
        raise DeliveryError("missing readings: " + "; ".join(problems))


def _fixed_timezone(data: xr.Dataset, period: pd.DatetimeIndex | None, clock: str) -> str:
    """Return the single UTC offset of `clock` over the delivery and run, or refuse a change."""
    points = data.indexes[TIME]
    if period is not None:
        points = points.union(period)
    low, high = points[0], points[-1]
    samples = points.union(pd.date_range(low, high, freq="D"))
    local = samples.tz_localize("UTC").tz_convert(clock)
    offsets = {stamp.utcoffset() for stamp in local}
    if len(offsets) != 1:
        raise DeliveryError(
            f"clock {clock!r}: its UTC offset changes between the first and the last time of the delivery or the run"
        )
    text = local[0].strftime("%z")
    return f"{text[:3]}:{text[3:]}"


def _apply(
    data: xr.Dataset,
    decision: str,
    selection: str,
    settings: Mapping[str, Any] | None = None,
) -> tuple[xr.Dataset, MethodStep]:
    """Run one registered change and return its data and step, as a `DeliveryError` on refusal."""
    try:
        return apply(data, decision, selection, settings)
    except OptionRefused as exc:
        raise DeliveryError(str(exc)) from exc


def _artifact(
    data: xr.Dataset,
    fields: Mapping[str, Any],
    *,
    form: str,
    product_class: str,
    target: str | Path,
    units: str,
    record_timezone: str,
    steps: Sequence[MethodStep],
) -> Artifact:
    """Return the artifact the seam is to write, with the record's facts from the source and changes."""
    names = [str(name) for name in data.data_vars]
    rename: Mapping[str, str] = {}
    for step in steps:
        if step.decision == "delivery_names":
            rename = step.settings.get("columns", {})

    def per_variable(value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        out = {}
        for name in names:
            original = str(rename.get(name, name))
            if original not in value:
                raise DeliveryError(f"a per-variable fact names no value for {original!r}")
            out[name] = value[original]
        return out

    source_units = fields.get("units")
    units_fact: Any = dict.fromkeys(names, units) if isinstance(source_units, Mapping) else units
    source_kinds = fields.get("quantity_kind")
    if source_kinds is None:
        raise DeliveryError("quantity_kind: the product's record states none")
    physical: dict[str, Any] = {
        "units": units_fact,
        "quantity_kind": per_variable(source_kinds),
        "timezone": record_timezone,
    }
    for name in ("timestep", "time_stamp_position", "crs"):
        if fields.get(name) is None:
            raise DeliveryError(f"{name}: the product's record states none")
        physical[name] = per_variable(fields[name])
    if fields.get("datum") is not None:
        physical["datum"] = per_variable(fields["datum"])

    extension: dict[str, Any] = {}
    for name in ("feature_id", "feature_authority"):
        if fields.get(name) is None:
            raise DeliveryError(f"{name}: the product's record states none")
        extension[name] = fields[name]

    retrieved = fields.get("retrieved_span")
    requested = fields.get("requested_span")
    if not isinstance(retrieved, Mapping) or not isinstance(requested, Mapping):
        raise DeliveryError("the product's record states no readable span")
    for name in names:
        data[name].attrs = {}
    return Artifact(
        data,
        Path(target),
        product_class,
        form,
        dict(retrieved),
        dict(requested),
        names,
        physical=physical,
        extension=extension,
    )
