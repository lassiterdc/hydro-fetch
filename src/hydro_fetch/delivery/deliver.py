"""Deliver a canonical product in the form a consumer's model reads.

``deliver`` reads the product and its record, runs the form's own check, moves stamps to the start
of their interval where the form's reader needs it, treats missing readings, converts units, sets
the clock and shortens names where the form asks, and writes the artifact through ``emit``. The
first step it records states the form, the request and the versions used. ``misfits`` compares that
record with a wanted delivery. A form states its own facts in the module of its writer
(``FORMS`` in the module the profile names), so a new form is one profile entry and one module.
A refusal raises ``DeliveryError`` and leaves nothing on disk.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.delivery.changes import FEATURE, FLAG, TIME, DeliveryError, apply, spans
from hydro_fetch.delivery.form import SAME_MAP, Form, load_form
from hydro_fetch.markers import replaces
from hydro_fetch.product.canonical import CanonicalJSONError, canonical_json
from hydro_fetch.product.container import FIELD_PREFIX, RECORD_NAME, ContainerError, open_artifact
from hydro_fetch.product.emit import Artifact, EmitError, FromParents, ParentArtifact, emit, span_days
from hydro_fetch.product.identity import SOURCE_LIST, STEP_LIST, Identity, MethodStep
from hydro_fetch.product.options import OptionRefused, load_registry
from hydro_fetch.product.projection import ProjectionError, read_parent
from hydro_fetch.product.record import ACTION_ID, ROOT_ID, SIDECAR_SUFFIX, RecordError, _add_parent, day_of

__all__ = ["DeliveryError", "deliver", "load", "misfits"]

# The decision whose step states the form and the request.
FORM_DECISION = "delivery_form"
# The request keys that select a treatment of missing readings.
TREATMENTS = ("missing_inside", "missing_ends")
# The map of a reduced product: its dimension, and the feature, cell, weight and fact of each entry.
MAP_DIM = "map_entry"
MAP_COORDS = ("map_feature", "map_x", "map_y", "map_weight", "map_cell_inside")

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
    product_class: str | None = None,
) -> Path:
    """Deliver the product at `product` in `form` to `target` and return the written path.

    `settings` is the request mapping: `units` and `clock` in every form, the form's own keys, and
    for a form whose reader fills gaps itself `run_period` and the treatments `missing_inside` and
    `missing_ends`. All missing and all unknown keys are named in one refusal, before the product
    is opened. The class of the delivery is that of the product unless `product_class` names one.
    A refusal raises `DeliveryError` and leaves nothing on disk.
    """
    request = _read_request(form, settings)
    form_spec, clock, period = request.form, request.clock, request.period
    data, fields = load(product)
    if product_class is None:
        product_class = fields.get("product_class")
        if not isinstance(product_class, str):
            raise DeliveryError(f"{product}: product_class: the product's record states none")
    if form_spec.check is not None:
        form_spec.check(data, fields, settings)

    data, form_step = _apply(data, FORM_DECISION, "registered")
    steps: list[MethodStep] = [replace(form_step, settings=request.stated)]
    if form_spec.holds_intervals and _one_fact(fields.get("time_stamp_position")) == "interval_end":
        step = _time_step(fields)
        data, stamp_step = _apply(data, "delivery_stamps", "interval_start", {"timestep": step.isoformat()})
        steps.append(stamp_step)
        fields = _at_interval_start(fields, step)
    if period is not None:
        expected = _expected_times(data.indexes[TIME], _time_step(fields), period, held=form_spec.holds_intervals)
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
    steps[0] = replace(form_step, settings={**request.stated, "versions": _versions(steps)})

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


def misfits(
    product: str | Path,
    form: str,
    target: str | Path,
    settings: Mapping[str, Any],
    *,
    product_class: str | None = None,
) -> tuple[str, ...]:
    """Return why the delivery at `target` does not fit the wanted one, or nothing when it fits.

    The arguments are those of `deliver`. The record beside `target` is compared with the product
    as it is now (its values and its record), the form, the settings, the product class and the
    value versions of the options the delivery itself used, `delivery_form` for the code that
    writes the form among them; an option that is gone has none. A record that is absent or
    unreadable, or that states no whole request or not one version for each step the delivery
    took, is a reason. A wanted request that `deliver` would refuse before it opens the product,
    and a product that cannot be read, raise `DeliveryError`. Only the record is read, never the delivered files.
    Ask once the product is finished: one that is still to be made again is compared as it stands.
    """
    request = _read_request(form, settings)
    try:
        parent = read_parent(product)
        wanted = _add_parent({}, {}, parent)
        if product_class is None and parent.root is not None:
            product_class = json.loads(parent.root.get("product_class", "null"))
    except (ContainerError, ProjectionError, RecordError, ValueError) as exc:
        raise DeliveryError(f"{product}: cannot read the product: {exc}") from exc
    path = Path(target)
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    try:
        graph = {entity["@id"]: entity for entity in json.loads(sidecar.read_text(encoding="utf-8"))["@graph"]}
        root = graph[ROOT_ID]
        inputs = [reference["@id"] for reference in graph[ACTION_ID]["object"]]
        inherited = {step["key"] for name in inputs for step in json.loads(graph[name].get(STEP_LIST, "[]"))}
        recorded = Identity.from_fields(root[SOURCE_LIST], root[STEP_LIST]).steps
        steps = [step for step in recorded if step.key not in inherited]
        made_class = json.loads(root["product_class"])
        stated = next(step.settings for step in steps if step.decision == FORM_DECISION)
        versions = [(entry["decision"], entry["option"], entry["value_version"]) for entry in stated["versions"]]
        if sorted((name, chosen) for name, chosen, _ in versions) != sorted((s.decision, s.option) for s in steps):
            return (f"record: {sidecar.name} states no version for each step of the delivery",)
        made = {"form": stated["form"], "product_class": made_class, **_labelled(stated["settings"])}
    except StopIteration:
        return (f"record: {sidecar.name} states no form and no request",)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return (f"record: {sidecar.name} cannot be read: {exc!r}",)

    reasons: list[str] = []
    if inputs != [wanted]:
        reasons.append(f"product: the delivery was made from another product or record than {product} holds now")
    asked = {"form": form, "product_class": product_class, **_labelled(request.stated["settings"])}
    for name in sorted(made.keys() | asked.keys()):
        if canonical_json(made.get(name)) != canonical_json(asked.get(name)):
            reasons.append(f"{name}: was {made.get(name)!r}, now {asked.get(name)!r}")
    decisions = load_registry().decisions
    for name, chosen, used in versions:
        option = decisions[name].options.get(chosen) if name in decisions else None
        current = None if option is None else option.value_version
        if current is None or used != current:
            reasons.append(f"version of {name}={chosen}: was {used!r}, now {current!r}")
    return tuple(reasons)


def _versions(steps: Sequence[MethodStep]) -> list[dict[str, Any]]:
    """Return the value version of the option of each step this delivery takes.

    The record's own field of versions joins them with those of the product, so a version there
    cannot be told to be the delivery's.
    """
    decisions = load_registry().decisions
    return [
        {
            "decision": step.decision,
            "option": step.option,
            "value_version": decisions[step.decision].options[step.option].value_version,
        }
        for step in steps
    ]


def _labelled(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Return the settings under names that no other fact of a delivery has."""
    return {f"settings.{name}": value for name, value in settings.items()}


def load(product: str | Path) -> tuple[xr.Dataset, dict[str, Any]]:
    """Read the record fields inside the artifact at `product` and its data.

    The dataset returned has the dimensions `time` and `feature`, the identifiers of
    `feature_id` on the feature dimension and the unit of each data variable in its attributes.
    Every other coordinate beside the time and the features is a mark and is kept as a coordinate,
    never as a measured variable, and so is a variable of the kind ``none``, such as a share. The
    map of a reduced product is taken out of the data, and the attribute ``SAME_MAP`` names for
    each feature the first one with the same cells, weights and facts of lying inside.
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
    data.attrs.pop(SAME_MAP, None)
    if MAP_DIM in data.dims:
        data = _take_map(data, ids, path)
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

    kinds = fields.get("quantity_kind")
    flags = [
        name for name in data.data_vars if (kinds.get(str(name)) if isinstance(kinds, Mapping) else kinds) == "none"
    ]
    for name in flags:
        data[name].attrs[FLAG] = True
    data = data.set_coords(flags)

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


def _take_map(data: xr.Dataset, ids: Sequence[str], path: Path) -> xr.Dataset:
    """Return the data without its map, noting for each feature the first one with equal entries."""
    absent = [name for name in MAP_COORDS if name not in data.variables or data[name].dims != (MAP_DIM,)]
    if absent:
        raise DeliveryError(f"{path}: the map lacks {', '.join(absent)} on the dimension {MAP_DIM}")
    entries: dict[str, list[tuple[Any, ...]]] = {}
    for name, *entry in zip(*(data[name].values.tolist() for name in MAP_COORDS), strict=True):
        entries.setdefault(str(name), []).append(tuple(entry))
    unmapped = [name for name in ids if name not in entries]
    if unmapped:
        raise DeliveryError(f"{path}: the map holds no cell of the feature(s) {', '.join(unmapped)}")
    first: dict[tuple[tuple[Any, ...], ...], str] = {}
    out = data.drop_vars(list(MAP_COORDS))
    out.attrs[SAME_MAP] = {name: first.setdefault(tuple(entries[name]), name) for name in ids}
    return out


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


@dataclass(frozen=True)
class _Request:
    """A checked request: the form's facts, the clock, the run period in UTC and what is recorded."""

    form: Form
    clock: str
    period: pd.DatetimeIndex | None
    stated: Mapping[str, Any]


def _read_request(form: str, settings: Mapping[str, Any]) -> _Request:
    """Check the request and return it with the one text of it that is recorded and compared.

    A key set to None is left out, as it is where the request is carried out, and the run period
    is stated in UTC, so two spellings of the same time are one request.
    """
    if not isinstance(settings, Mapping):
        raise DeliveryError("settings: must be a mapping of the request's keys")
    form_spec = _form_of_request(form, settings)
    for key in TREATMENTS:
        reason = form_spec.refuses.get(settings.get(key)) if isinstance(settings.get(key), str) else None
        if reason is not None:
            raise DeliveryError(f"{key}: {reason}")
    clock = _clock(settings["clock"])
    period = _run_period(settings["run_period"], clock) if form_spec.fills_gaps else None
    kept = {name: value for name, value in settings.items() if value is not None}
    if period is not None:
        kept["run_period"] = [_iso(stamp) for stamp in period]
    try:
        stated = json.loads(canonical_json({"form": form, "settings": kept}))
    except CanonicalJSONError as exc:
        raise DeliveryError(f"settings: cannot be recorded as plain data: {exc}") from exc
    return _Request(form_spec, clock, period, stated)


def _required_keys(form_spec: Form) -> tuple[str, ...]:
    """Return the request keys the form requires, the shared ones first."""
    period = ("run_period",) if form_spec.fills_gaps else ()
    return tuple(dict.fromkeys(("units", "clock", *period, *form_spec.settings)))


def _form_of_request(name: str, settings: Mapping[str, Any]) -> Form:
    """Return the facts of the form for this request, refusing every missing and unknown key at once.

    A form with several uses gives the facts of the one the request names. While none is named,
    the keys every use requires are missing and those no use knows are unknown.
    """
    form_spec = load_form(name)
    use = settings.get("use")
    if form_spec.uses and use is not None:
        if not isinstance(use, str) or use not in form_spec.uses:
            raise DeliveryError(f"use {use!r}: the form {name} accepts only {', '.join(form_spec.uses)}")
        form_spec = form_spec.uses[use]
    forms = list(form_spec.uses.values()) or [form_spec]
    keys = [_required_keys(one) for one in forms]
    known = {*(key for one in keys for key in one), *(TREATMENTS if any(one.fills_gaps for one in forms) else ())}
    missing = [key for key in keys[0] if all(key in one for one in keys) and settings.get(key) is None]
    unknown = sorted(str(key) for key in settings if key not in known)
    parts = [f"{label} {', '.join(found)}" for label, found in (("missing", missing), ("unknown", unknown)) if found]
    if parts:
        raise DeliveryError("settings: " + "; ".join(parts))
    return form_spec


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


def _at_interval_start(fields: Mapping[str, Any], step: pd.Timedelta) -> dict[str, Any]:
    """Return the record fields of a product whose stamps moved from the end of an interval to its start."""
    moved = dict(fields)
    moved["time_stamp_position"] = "interval_start"
    for name in ("requested_span", "retrieved_span"):
        span = fields.get(name)
        if not isinstance(span, Mapping) or "valid_time" not in span:
            raise DeliveryError(f"{name}: the product's record states no readable span of time")
        try:
            bounds = [pd.Timestamp(bound).tz_convert("UTC").tz_localize(None) - step for bound in span["valid_time"]]
        except (TypeError, ValueError) as exc:
            raise DeliveryError(f"{name}: the product's record states no readable span of time: {exc}") from exc
        moved[name] = {**span, "valid_time": [_iso(bound) for bound in bounds]}
    return moved


def _expected_times(
    index: pd.DatetimeIndex, step: pd.Timedelta, period: pd.DatetimeIndex, *, held: bool = False
) -> pd.DatetimeIndex:
    """Return every expected time: the product's stamps, continued by its step to the run's ends.

    With `held`, a value applies from its stamp for one step: the first time is the start of the
    interval that holds the start of the run, and the last interval reaches the end of the run.
    Otherwise the two ends of the run are times of their own.
    """
    if bool(((index - index[0]) % step != pd.Timedelta(0)).any()):
        raise DeliveryError("timestep: a product stamp does not lie on the time step")
    base, last = index[0], index[-1]
    try:
        period = period.as_unit(index.unit)
        if held:
            before = max(-((period[0] - base) // step), 0)
            after = max(-((last - period[1]) // step) - 1, 0)
            return pd.date_range(base - before * step, last + after * step, freq=step)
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


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:308-335",
    pair_id="swmm-missing-rain",
)
@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273",
    pair_id="swmm-missing-level",
)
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
