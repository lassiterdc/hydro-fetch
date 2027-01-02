"""The one write path: merge, validate, record and write an artifact with its sidecar.

`emit` reads no configuration and no log. What it records comes from the artifact, its origin,
the run context and the records its parents carry. The artifact and its sidecar are written under
temporary names beside the target, and the sidecar is renamed first, so an artifact that exists
has its sidecar. `stamp_run_end` later adds the end of a run to the sidecars that run wrote.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import cache
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Any

import xarray as xr

from hydro_fetch.product.canonical import CanonicalJSONError, canonical_json
from hydro_fetch.product.container import FIELD_PREFIX, ContainerError
from hydro_fetch.product.identity import (
    CHAIN_ROLE,
    SOURCE_LIST,
    STEP_LIST,
    Identity,
    IdentityError,
    MethodStep,
    Parent,
    SourceEntry,
    _normalize_extent,
    derive,
)
from hydro_fetch.product.names import Held, HoldingError, hold_name
from hydro_fetch.product.options import (
    GIVES_PRODUCT,
    GIVES_RESULT,
    INPUT_ROLE,
    KINDS,
    SUPPORTED,
    Kind,
    OptionRefused,
    Registry,
    RegistryError,
    current_value_versions,
    days_read,
    follow_kind,
    load_registry,
)
from hydro_fetch.product.profile import Profile, load_profile
from hydro_fetch.product.projection import ProjectionError, read_parent
from hydro_fetch.product.record import (
    ROOT_ID,
    SIDECAR_SUFFIX,
    ParentRecord,
    RecordError,
    ResultProduct,
    Retrieval,
    build_record,
    build_result_record,
    day_of,
    deterministic_record,
    retrievals_from_selection,
    source_files,
    volatile_place,
    with_volatile,
)
from hydro_fetch.product.result import (
    RESULT_MARK_VALUE,
    FromProducts,
    ProductFiles,
    Result,
    ResultError,
    declare_result,
    load_result_form,
    missing_origin_fields,
    normalize_inputs,
)
from hydro_fetch.product.schema import NOT_APPLICABLE, SchemaError, ValueWatch, declare
from hydro_fetch.product.transform import Disposition, TransformError, identity_map

__all__ = [
    "Artifact",
    "EmitError",
    "FromParents",
    "FromProducts",
    "FromRequest",
    "ParentArtifact",
    "ProductFiles",
    "Result",
    "RunContext",
    "emit",
    "origin_from_records",
    "recorded_days",
    "span_days",
    "stamp_run_end",
]

SOURCE_ROLE = "source"
REFUSALS = (
    CanonicalJSONError,
    ContainerError,
    IdentityError,
    OptionRefused,
    ProjectionError,
    RecordError,
    ResultError,
    SchemaError,
    TransformError,
)
_MISSING = object()


class EmitError(ValueError):
    """An artifact cannot be emitted."""


@dataclass(frozen=True)
class Artifact:
    """The data to write, where and as what, and the facts it states about itself.

    `extent` is what the data holds and `requested_extent` what was asked for, both per axis role.
    `variables` names the data variables. `physical` and `extension` hold the fields of those
    profile groups that this artifact states itself; a derived artifact carries its parents' value
    of an applicable field it does not state.
    """

    data: xr.Dataset
    path: str | Path | Held
    product_class: str
    format: str
    extent: Mapping[str, Any]
    requested_extent: Mapping[str, Any]
    variables: Sequence[str]
    physical: Mapping[str, Any] = field(default_factory=dict)
    extension: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParentArtifact:
    """One input artifact of a derivation and the role it plays."""

    path: str | Path
    role: str = CHAIN_ROLE


@dataclass(frozen=True)
class FromParents:
    """The origin of a derived artifact: its parents, the steps applied and the lost days listed."""

    parents: Sequence[ParentArtifact]
    steps: Sequence[MethodStep] = ()
    lost_days: Mapping[str, Sequence[Any]] | None = None


@dataclass(frozen=True)
class FromRequest:
    """The origin of retrieved data: the source, the retrieved files, the steps and the lost days.

    `quantities` maps a variable to the quantity of the dataset it holds. A variable that has the
    name of a quantity of the dataset needs no entry.
    """

    source: SourceEntry
    retrievals: Sequence[Retrieval]
    steps: Sequence[MethodStep] = ()
    lost_days: Mapping[str, Sequence[Any]] | None = None
    quantities: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RunContext:
    """The facts of the emitting run, supplied once per process.

    `volatile` holds values of the profile's volatile fields; they reach the sidecar only.
    """

    code_identity: str
    config_identity: str
    volatile: Mapping[str, Any] = field(default_factory=dict)


def _check_registered(origin: FromParents | FromRequest) -> None:
    """Refuse a new step or a source that the registry does not list as supported.

    A step must be an option for a product: an option that gives a result is never one.
    """
    registry = load_registry()
    for step in origin.steps:
        decision = registry.decisions.get(step.decision)
        option = None if decision is None else decision.options.get(step.option)
        if option is None or option.state != SUPPORTED:
            raise EmitError(f"step {step.decision}={step.option}: not registered as a supported option")
        if option.gives != GIVES_PRODUCT:
            raise EmitError(f"step {step.decision}={step.option}: gives a result and is not a step of a product")
    if isinstance(origin, FromRequest):
        dataset = registry.datasets.get(origin.source.dataset)
        if dataset is None or dataset.state != SUPPORTED:
            raise EmitError(f"source {origin.source.dataset!r}: not registered as a supported dataset")
        if dataset.version != origin.source.version:
            raise EmitError(
                f"source {origin.source.dataset!r}: version {origin.source.version!r} differs from "
                f"the registered version {dataset.version!r}"
            )


def _read_parents(
    origin: FromParents, profile: Profile
) -> tuple[list[ParentRecord], list[Parent], list[Mapping[str, Any]]]:
    """Return each parent's record, its identity and extent, and the facts its record states."""
    records, parents, roots = [], [], []
    for item in origin.parents:
        record = read_parent(item.path, profile=profile)
        records.append(record)
        root = record.root
        if root is None or SOURCE_LIST not in root:
            parents.append(Parent(Identity(), role=item.role))
            roots.append({})
            continue
        try:
            identity = Identity.from_fields(root[SOURCE_LIST], root[STEP_LIST])
            extent = json.loads(root["retrieved_span"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EmitError(f"{item.path}: its record holds no readable identity: {exc}") from exc
        parents.append(Parent(identity, extent, item.role))
        roots.append(root)
    return records, parents, roots


def _carried(name: str, roots: Sequence[Mapping[str, Any]], variables: Sequence[str], per_variable: bool) -> Any:
    """Return the value of field `name` that every parent states, or None."""
    if not roots or not all(name in root for root in roots):
        return None
    texts = {root[name] for root in roots}
    if len(texts) != 1:
        return None
    value = json.loads(texts.pop())
    if value == NOT_APPLICABLE:
        return None
    if not per_variable or not isinstance(value, Mapping):
        return value
    # A per-variable fact carries only when it covers every variable of the new artifact.
    if not set(variables) <= set(value):
        return None
    return {variable: value[variable] for variable in variables}


def _declared_fields(
    artifact: Artifact, roots: Sequence[Mapping[str, Any]], profile: Profile, watched: Collection[str]
) -> dict[str, str]:
    """Return the physical and extension fields of the new record as canonical JSON text."""
    variables = list(artifact.variables)
    on_variables = {
        name for name in profile.fields_in("physical") for var in variables if name in artifact.data[var].attrs
    }
    stated = {*artifact.physical, *artifact.extension}
    dispositions = identity_map(artifact.product_class, stated | on_variables, profile=profile)
    entry = profile.classes[artifact.product_class]
    unknown = sorted(set(artifact.extension) - set(entry.extension_fields))
    if unknown:
        raise EmitError(f"class {entry.name} declares no extension field {', '.join(unknown)}")

    physical, extension = dict(artifact.physical), dict(artifact.extension)
    for name, disposition in dispositions.items():
        if disposition is not Disposition.CARRY:
            continue
        is_extension = name in entry.extension_fields
        if (value := _carried(name, roots, variables, not is_extension)) is not None:
            (extension if is_extension else physical)[name] = value

    out = declare(
        artifact.data,
        artifact.product_class,
        physical,
        profile=profile,
        calendar=profile.formats[artifact.format].channel_class == "container",
        watched=watched,
    )
    for name in entry.extension_fields:
        if extension.get(name) is None:
            raise EmitError(f"{name}: required for class {entry.name} and not stated")
        out[name] = canonical_json(extension[name])
    return out


@cache
def _writes_directory(writer: Callable[..., None]) -> bool:
    """Whether `writer` makes a directory store, found by writing an empty dataset once.

    The record names the artifact as a file or a directory and is embedded while it is written.
    """
    with TemporaryDirectory() as scratch:
        probe = Path(scratch) / "probe"
        writer(xr.Dataset(), probe, fields={}, record="{}")
        return probe.is_dir()


def _per_variable(value: Any, names: Sequence[str]) -> dict[str, Any]:
    """Return a fact stated once or per variable as one value per variable of `names`."""
    if isinstance(value, Mapping):
        return {name: value[name] for name in names}
    return dict.fromkeys(names, value)


def _source_quantity(registry: Any, origin: FromRequest, variable: str) -> Kind | None:
    """Return the kind a retrieved variable states: the one of its quantity, or none for a flag."""
    dataset = registry.datasets[origin.source.dataset]
    name = origin.quantities.get(variable, variable)
    if name not in dataset.quantities:
        if variable in origin.quantities:
            raise EmitError(f"{variable}: quantity {name!r} is not a quantity of dataset {origin.source.dataset!r}")
        return None
    quantity = dataset.quantities[name]
    return None if quantity.kind is None else Kind(quantity.kind, quantity.time)


def _record_kinds(root: Mapping[str, Any], variables: Iterable[str]) -> dict[str, Kind | None]:
    """Return the kind each parent variable records, with instant or period from its time stamp position."""
    kinds = json.loads(root["quantity_kind"])
    positions = json.loads(root["time_stamp_position"])
    out: dict[str, Kind | None] = {}
    for name in variables:
        kind = kinds[name] if isinstance(kinds, Mapping) else kinds
        position = positions[name] if isinstance(positions, Mapping) else positions
        out[name] = None if kind == "none" else Kind(kind, "instant" if position == "instantaneous" else "period")
    return out


def _kind_gate(
    origin: FromParents | FromRequest,
    records: Sequence[ParentRecord],
    parents: Sequence[Parent],
    roots: Sequence[Mapping[str, Any]],
    registry: Any,
) -> bool:
    """Whether the history is complete and the registry holds every option of it."""
    if isinstance(origin, FromParents):
        if not records or not all(record.chain_complete and record.root is not None for record in records):
            return False
        if any("quantity_kind" not in root or "time_stamp_position" not in root for root in roots):
            return False
    for parent in parents:
        for step in parent.identity.steps:
            decision = registry.decisions.get(step.decision)
            option = None if decision is None else decision.options.get(step.option)
            if option is None or option.state != SUPPORTED or option.gives != GIVES_PRODUCT:
                return False
    return True


def _role_pool(roles: Mapping[str, dict[str, list[Kind | None]]], role: str) -> dict[str, list[Kind | None]]:
    """Return the variables of `role`, with `source` and `input` standing for each other."""
    if role in roles:
        return roles[role]
    if role == INPUT_ROLE and SOURCE_ROLE in roles:
        return roles[SOURCE_ROLE]
    if role == SOURCE_ROLE and INPUT_ROLE in roles:
        return roles[INPUT_ROLE]
    return {}


def _role_keys(role: str) -> tuple[str, ...]:
    """Return the names a `uses` entry may give the input of `role`."""
    if role in (INPUT_ROLE, SOURCE_ROLE):
        return (role, SOURCE_ROLE if role == INPUT_ROLE else INPUT_ROLE)
    return (role,)


def _step_input_facts(
    step: MethodStep,
    name: str,
    role: str,
    entry: Any,
    roles: Mapping[str, dict[str, list[Kind | None]]],
    origin: FromParents | FromRequest,
    registry: Any,
    variables: Sequence[str],
) -> list[Kind | None]:
    """Return the facts of the variable a step reads for `name` in `role`."""
    pool = _role_pool(roles, role)
    if entry is not _MISSING:
        for key in _role_keys(role):
            if key in entry:
                source = entry[key]
                if source in pool:
                    return pool[source]
                if isinstance(origin, FromRequest):
                    dataset = registry.datasets[origin.source.dataset]
                    if source in dataset.quantities or source in origin.quantities or source in variables:
                        return [_source_quantity(registry, origin, source)]
                raise EmitError(
                    f"{name}: step {step.decision}={step.option}: role {role!r} has no input variable {source!r}"
                )
    if name in pool:
        return pool[name]
    with_kind = [other for other, facts in pool.items() if any(fact is not None for fact in facts)]
    if len(with_kind) == 1:
        return pool[with_kind[0]]
    raise EmitError(f"{name}: step {step.decision}={step.option}: no input variable in role {role!r}")


def _check_quantity_kinds(
    origin: FromParents | FromRequest,
    variables: Sequence[str],
    declared: Mapping[str, str],
    roots: Sequence[Mapping[str, Any]],
    parents: Sequence[Parent],
    records: Sequence[ParentRecord],
) -> None:
    """Refuse a stated kind the registry gives otherwise, along each variable's own path.

    The check goes variable by variable, one write at a time: it starts from what the inputs
    state and follows only the steps of this write. It runs only when the history is complete and
    the registry holds every option of it; otherwise the statement stands as given.
    """
    registry = load_registry()
    if not _kind_gate(origin, records, parents, roots, registry):
        return
    stated = _per_variable(json.loads(declared["quantity_kind"]), variables)

    roles: dict[str, dict[str, list[Kind | None]]] = {}
    if isinstance(origin, FromRequest):
        names = set(registry.datasets[origin.source.dataset].quantities) | set(origin.quantities)
        roles[SOURCE_ROLE] = {name: [_source_quantity(registry, origin, name)] for name in names}
    else:
        for parent, root in zip(parents, roots, strict=True):
            held = {
                name for entry in parent.identity.entries if entry.final is not None for name in entry.final.variables
            }
            bucket = roles.setdefault(parent.role, {})
            for name, fact in _record_kinds(root, held).items():
                bucket.setdefault(name, []).append(fact)
    current: dict[str, list[Kind | None]] = {}
    for bucket in roles.values():
        for name, facts in bucket.items():
            current.setdefault(name, facts)
    # One chain pool carries what the inputs state and what each step makes, so a step output
    # never hides an input the next step reads by its own name.
    chain = roles.setdefault(INPUT_ROLE, roles.get(SOURCE_ROLE, {}))

    for step in origin.steps:
        option = registry.decisions[step.decision].options[step.option]
        option_roles = list(option.margins)
        produced = list(step.produces)
        if produced and all(step.uses.get(name) == {} for name in produced):
            raise EmitError(f"step {step.decision}={step.option}: makes no variable other than a flag")
        made: dict[str, list[Kind | None]] = {}
        for name in produced:
            entry = step.uses.get(name, _MISSING)
            if entry is not _MISSING:
                allowed = {key for role in option_roles for key in _role_keys(role)}
                extra = sorted(str(key) for key in entry if key not in allowed)
                if extra:
                    raise EmitError(
                        f"{name}: step {step.decision}={step.option}: uses names no role {extra[0]!r} of the option"
                    )
            if entry is not _MISSING and not entry:
                # A variable whose entry is empty, such as a new flag, states none.
                made[name] = [None]
                continue
            facts = {
                role: _step_input_facts(step, name, role, entry, roles, origin, registry, variables)
                for role in option_roles
            }
            if all(fact is None for column in facts.values() for fact in column):
                # Every input read is a flag, so the output is a flag too.
                made[name] = [None]
                continue
            made[name] = [follow_kind(step.decision, step.option, facts, registry=registry)]
        # Every output of one step is resolved against the pool as it stood before the step.
        chain.update(made)
        current.update(made)

    for name in variables:
        facts = current.get(name)
        if facts is None:
            if not isinstance(origin, FromRequest):
                raise EmitError(f"{name}: no input states a quantity kind for the variable")
            facts = [_source_quantity(registry, origin, name)]
        kinds = sorted({"none" if fact is None else fact.kind for fact in facts})
        if len(kinds) != 1:
            raise EmitError(f"{name}: its inputs state different quantity kinds {', '.join(kinds)}")
        expected = kinds[0]
        if stated[name] != expected:
            raise EmitError(
                f"{name}: quantity_kind {stated[name]!r} differs from the kind {expected!r} the inputs give"
            )


def _check_kind_units(artifact: Artifact, identity: Identity, declared: Mapping[str, str], profile: Profile) -> None:
    """Refuse a unit that is not the one the registry gives for the stated kind.

    The rule holds for netCDF and zarr files whose history names a registered dataset, so a
    delivery in feet or a product of a file without a record keeps its unit.
    """
    if profile.formats[artifact.format].channel_class != "container" or "units" not in declared:
        return
    registry = load_registry()
    if not any(source.dataset in registry.datasets for source in identity.sources):
        return
    kinds = _per_variable(json.loads(declared["quantity_kind"]), artifact.variables)
    units = _per_variable(json.loads(declared["units"]), artifact.variables)
    for name in artifact.variables:
        kind = kinds[name]
        if kind not in KINDS:
            continue
        expected = registry.units[kind]
        if units[name] != expected:
            raise EmitError(
                f"{name}: quantity_kind {kind!r} states the unit {units[name]!r}; "
                f"the registry gives {expected!r} for a {kind}"
            )


def _labels(values: Iterable[str | None]) -> list[str | None]:
    """Return the labels once each, a missing label beside the known ones."""
    return sorted(set(values), key=lambda label: (label is not None, label or ""))


def _value_versions(
    origin: FromParents | FromRequest,
    roots: Sequence[Mapping[str, Any]],
    identity: Identity,
    registry: Registry,
) -> dict[str, Any]:
    """Return the recorded labels: those of the parents and those of the work done now.

    An option of the parents stays only while the option stands in the step list of the new
    product. A parent without a record adds a missing shared label.
    """
    options: dict[tuple[str, str], set[str | None]] = {}
    shared: set[str | None] = set()
    for root in roots:
        text = None if not root else root.get("value_versions")
        if text is None:
            shared.add(None)
            continue
        try:
            recorded = json.loads(text)
            for entry in recorded["options"]:
                key = (entry["decision"], entry["option"])
                options.setdefault(key, set()).update(entry["labels"])
            shared.update(recorded["shared"]["labels"])
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise EmitError(f"a parent record holds no readable value_versions field: {exc}") from exc
    try:
        current = current_value_versions(origin.steps, registry=registry)
    except (OptionRefused, RegistryError) as exc:
        raise EmitError(str(exc)) from exc
    for entry in current["options"]:
        options.setdefault((entry["decision"], entry["option"]), set()).update(entry["labels"])
    shared.update(current["shared"]["labels"])
    used = {(step.decision, step.option) for step in identity.steps}
    return {
        "options": [
            {"decision": decision, "option": option, "labels": _labels(values)}
            for (decision, option), values in sorted(options.items())
            if (decision, option) in used
        ],
        "shared": {"labels": _labels(shared)},
    }


def _single_value(value: Any) -> Any:
    """Return the one value of a fact stated per variable, or None when it is mixed."""
    if isinstance(value, Mapping):
        values = {canonical_json(item): item for item in value.values()}
        return next(iter(values.values())) if len(values) == 1 else None
    return value


def _physical_fact(declared: Mapping[str, str], name: str) -> Any:
    """Return the stated value of a physical fact of the artifact, or None when it is mixed."""
    text = declared.get(name)
    if text is None:
        return None
    return _single_value(json.loads(text))


def _root_fact(root: Mapping[str, Any], name: str) -> Any:
    """Return the single JSON value of a field of a parent record, or None when it is mixed."""
    text = root.get(name)
    if text is None:
        return None
    try:
        return _single_value(json.loads(text))
    except (TypeError, ValueError) as exc:
        raise EmitError(f"a parent record holds no readable {name} field: {exc}") from exc


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(UTC).replace(tzinfo=None)
    return stamp


def span_days(
    extent: Mapping[str, Any],
    *,
    position: Any = None,
    timestep: Any = None,
    profile: Profile | None = None,
) -> tuple[date, date] | None:
    """Return the first and last UTC day a product extent spans, or None when it names no day.

    A stamp at the end of the interval that is 00:00 closes the last period of the day before,
    so it belongs to that day. A calendar time step P1M or P1Y covers whole months or years.
    """
    profile = profile or load_profile()
    axis = next((name for name, role in profile.axis_roles.items() if role.standard_name == "time"), None)
    if axis is None or axis not in extent:
        return None
    bounds = extent[axis]
    if isinstance(bounds, str | bytes) or not isinstance(bounds, Sequence) or len(bounds) != 2:
        return None
    low, high = (_stamp(value) for value in bounds)
    if low is None or high is None:
        return None
    if timestep == "P1M":
        first = low.date().replace(day=1)
        after = high.date().replace(day=1) + timedelta(days=32)
        return first, after.replace(day=1) - timedelta(days=1)
    if timestep == "P1Y":
        return date(low.year, 1, 1), date(high.year, 12, 31)
    if position == "interval_end":
        low -= timedelta(microseconds=1)
        high -= timedelta(microseconds=1)
    return low.date(), high.date()


def _stated_days(origin: FromParents | FromRequest) -> dict[str, set[date]]:
    """Return the days the writer states as lost for each dataset."""
    raw = origin.lost_days
    if raw is None:
        raise EmitError("lost_days: the write leaves out the days accepted as lost")
    if not isinstance(raw, Mapping):
        raise EmitError(f"lost_days: must map a dataset to its days, got {type(raw).__name__}")
    stated: dict[str, set[date]] = {}
    for dataset, values in raw.items():
        if not isinstance(dataset, str) or not dataset:
            raise EmitError(f"lost_days: {dataset!r} is not a dataset name")
        if isinstance(values, str | bytes) or not isinstance(values, Iterable):
            raise EmitError(f"lost_days: {dataset}: days must be a list")
        for value in values:
            try:
                day = day_of(value, f"lost_days: {dataset}")
            except RecordError as exc:
                raise EmitError(str(exc)) from exc
            stated.setdefault(dataset, set()).add(day)
    return {dataset: days for dataset, days in stated.items() if days}


def recorded_days(root: Mapping[str, Any], path: str | Path, *, profile: Profile) -> tuple[date, date] | None:
    """Return the first and last UTC day the record of the product at `path` spans, or None.

    `root` holds the fields of that record.
    """
    span = root.get("retrieved_span")
    if span is None:
        return None
    try:
        extent = json.loads(span)
    except (TypeError, ValueError) as exc:
        raise EmitError(f"{path}: its record holds no readable retrieved span: {exc}") from exc
    try:
        return span_days(
            extent,
            position=_root_fact(root, "time_stamp_position"),
            timestep=_root_fact(root, "timestep"),
            profile=profile,
        )
    except (TypeError, ValueError) as exc:
        raise EmitError(f"{path}: its record holds no readable span: {exc}") from exc


@dataclass(frozen=True)
class _ParentFacts:
    datasets: frozenset[str]
    days: tuple[date, date] | None
    lost: frozenset[tuple[str, date]]


def _parent_facts(record: ParentRecord, profile: Profile) -> _ParentFacts | None:
    """Return what a parent record says of its datasets, its days and the days it lists."""
    root = record.root
    if root is None:
        return None
    datasets: set[str] = set()
    text = root.get("source_list")
    if text is not None:
        try:
            datasets = {entry["dataset"] for entry in json.loads(text)}
        except (TypeError, ValueError, KeyError) as exc:
            raise EmitError(f"{record.path}: its record holds no readable source list: {exc}") from exc
    days = recorded_days(root, record.path, profile=profile)
    lost: set[tuple[str, date]] = set()
    text = root.get("lost_days")
    if text is not None:
        try:
            for entry in json.loads(text):
                lost.add((entry["dataset"], day_of(entry["day"])))
        except (TypeError, ValueError, KeyError, RecordError) as exc:
            raise EmitError(f"{record.path}: its record holds no readable lost days: {exc}") from exc
    return _ParentFacts(frozenset(datasets), days, frozenset(lost))


def _each_day(days: tuple[date, date]) -> Iterable[date]:
    first, last = days
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


def _check_lost_days(
    origin: FromParents | FromRequest,
    stated: Mapping[str, set[date]],
    days: tuple[date, date] | None,
    records: Sequence[ParentRecord],
    *,
    profile: Profile,
) -> None:
    """Refuse a stated day outside the days read and a statement that disagrees with the parents."""

    def inside(day: date) -> bool:
        return days is not None and days[0] <= day <= days[1]

    for dataset, listed in sorted(stated.items()):
        for day in sorted(listed):
            if not inside(day):
                raise EmitError(f"lost_days: {dataset}: the day {day.isoformat()} lies outside the days read")
    if not isinstance(origin, FromParents):
        return
    for record in records:
        facts = _parent_facts(record, profile)
        if facts is None:
            continue
        for dataset, day in sorted(facts.lost):
            if inside(day) and day not in stated.get(dataset, ()):
                raise EmitError(f"lost_days: {dataset}: the day {day.isoformat()} is listed by a parent and left out")
        if facts.days is None:
            continue
        for dataset in sorted(facts.datasets):
            for day in _each_day(facts.days):
                if inside(day) and (dataset, day) not in facts.lost and day in stated.get(dataset, ()):
                    raise EmitError(
                        f"lost_days: {dataset}: the day {day.isoformat()} is covered by a parent that does not list it"
                    )


def _lost_days_entries(stated: Mapping[str, set[date]]) -> list[dict[str, str]]:
    return [
        {"dataset": dataset, "day": day.isoformat()} for dataset, days in sorted(stated.items()) for day in sorted(days)
    ]


def origin_from_records(
    selections: Sequence[Any],
    *,
    source: SourceEntry,
    steps: Sequence[MethodStep] = (),
    lost_days: Mapping[str, Sequence[Any]] | None = None,
    quantities: Mapping[str, str] | None = None,
) -> FromRequest:
    """Return the origin of a retrieval product from records another process wrote.

    A selection is the content of one retrieval record as plain data and the file names chosen
    in it; :func:`hydro_fetch.product.record.retrievals_from_selection` turns each chosen file
    into a retrieval. The source, the steps and the days accepted as lost are given beside the
    records. A refusal raises `EmitError` naming the record and the file or fact.
    """
    if lost_days is None:
        raise EmitError("lost_days: the write leaves out the days accepted as lost")
    if isinstance(selections, str | bytes | Mapping) or not isinstance(selections, Sequence):
        raise EmitError("selections: must be a list of selections")
    retrievals: list[Retrieval] = []
    for selection in selections:
        try:
            retrievals.extend(retrievals_from_selection(selection))
        except RecordError as exc:
            raise EmitError(str(exc)) from exc
    if not retrievals:
        raise EmitError("selections: chooses no file")
    return FromRequest(
        source=source,
        retrievals=tuple(retrievals),
        steps=tuple(steps),
        lost_days=lost_days,
        quantities={} if quantities is None else dict(quantities),
    )


def _with_units(data: xr.Dataset, variables: Sequence[str], declared: Mapping[str, str]) -> xr.Dataset:
    """Return `data` with the stated unit as the attribute `units` of each numeric variable.

    `declare` has already refused an attribute that states another unit than the record.
    """
    stated = json.loads(declared["units"]) if "units" in declared else NOT_APPLICABLE
    if stated == NOT_APPLICABLE:
        return data
    out = data.copy(deep=False)
    for name, unit in _per_variable(stated, variables).items():
        variable = out.variables[name]
        if variable.dtype.kind in "iuf":
            variable.attrs = {**variable.attrs, "units": unit}
    return out


def _write_under(
    artifact: Artifact | Result,
    path: Path,
    held: Held,
    record: Any,
    writer: Callable[..., None],
    *,
    fields: Mapping[str, str] | None = None,
    watches: Mapping[str, ValueWatch] = MappingProxyType({}),
) -> Path:
    """Write the artifact and its sidecar into the held name's `new/` and publish the pair."""
    if not held.active:
        raise HoldingError(f"{path}: the hold of the name has ended")
    if held.standing is not None and not held.replace:
        raise EmitError(f"{path}: already exists")
    staged = held.new_dir / path.name
    staged_sidecar = held.new_dir / (path.name + SIDECAR_SUFFIX)
    try:
        held.new_dir.mkdir(parents=False, exist_ok=False)
        try:
            writer(artifact.data, staged, fields=record.fields if fields is None else fields, record=record.in_band())
        except REFUSALS as exc:
            raise EmitError(f"{path}: {exc}") from exc
        for name, watch in watches.items():
            if not watch.holds():
                raise EmitError(f"{path}: {name}: holds no valid value")
        staged_sidecar.write_text(record.sidecar(), encoding="utf-8")
        return held.publish()
    finally:
        held.clear_staging()


def _product_summary(role: str, files: Sequence[str | Path], profile: Profile) -> ResultProduct:
    """Return the entry of one product read by a result: its files, identity and whole records."""
    records = [read_parent(path, profile=profile) for path in files]
    named = tuple((Path(record.path).name, record.digest) for record in records)
    documents: list[tuple[dict[str, Any], dict[str, str] | None]] = []
    for record in records:
        if record.document is None:
            continue
        document = deterministic_record(record.document)
        root = next((entity for entity in document["@graph"] if entity["@id"] == ROOT_ID), {})
        identity = (
            {"source_list": root["source_list"], "step_list": root["step_list"]}
            if "source_list" in root and "step_list" in root
            else None
        )
        documents.append((document, identity))
    if not documents:
        return ResultProduct(role=role, files=named, identity=None, records=(), complete=False)
    identities = {canonical_json(identity) for _, identity in documents}
    if len(identities) > 1:
        raise EmitError(f"role {role!r}: the files of one product carry different identities")
    identity = documents[0][1]
    distinct = {canonical_json(document): document for document, _ in documents}
    kept = [distinct[key] for key in sorted(distinct)]
    complete = len(documents) == len(records) and all(
        record.chain_complete for record in records if record.document is not None
    )
    return ResultProduct(role=role, files=named, identity=identity, records=kept, complete=complete)


def _check_result_steps(origin: FromProducts, registry: Registry) -> list[MethodStep]:
    """Check the methods of a result and require at least one option that gives a result."""
    steps = list(origin.steps)
    if not steps or not all(isinstance(step, MethodStep) for step in steps):
        raise EmitError("steps: a result names at least one method step")
    if not any(
        (decision := registry.decisions.get(step.decision)) is not None
        and (option := decision.options.get(step.option)) is not None
        and option.gives == GIVES_RESULT
        for step in steps
    ):
        raise EmitError("steps: a result names at least one option that gives a result")
    for step in steps:
        decision = registry.decisions.get(step.decision)
        option = None if decision is None else decision.options.get(step.option)
        if option is None or option.state != SUPPORTED:
            raise EmitError(f"step {step.decision}={step.option}: not registered as a supported option")
        if not step.produces:
            raise EmitError(f"step {step.decision}={step.option}: names no variable it made")
        required = {name for name, setting in option.settings.items() if not setting.supplied}
        missing = sorted(required - set(step.settings))
        if missing:
            raise EmitError(f"step {step.decision}={step.option}: states no setting {missing[0]!r}")
        extra = sorted(set(step.settings) - set(option.settings))
        if extra:
            raise EmitError(f"step {step.decision}={step.option}: unknown setting {extra[0]!r}")
    return steps


def _result_methods(steps: Sequence[MethodStep], registry: Registry) -> list[dict[str, Any]]:
    """Return the method entries of a result in order, each with its label and what it made."""
    entries = []
    for step in steps:
        option = registry.decisions[step.decision].options[step.option]
        entries.append(
            {
                "decision": step.decision,
                "option": step.option,
                "settings": dict(step.settings),
                "value_version": option.value_version,
                "produces": list(step.produces),
            }
        )
    return entries


def _emit_result(artifact: Result, origin: FromProducts, run_context: RunContext) -> Path:
    """Write a result and its sidecar, refusing a mismatched origin or a bad form."""
    profile = load_profile()
    form = load_result_form()
    path = Path(artifact.path)
    held_name = artifact.path if isinstance(artifact.path, Held) else None
    if held_name is None and os.path.lexists(path):
        raise EmitError(f"{path}: already exists")
    if artifact.format not in profile.formats:
        raise EmitError(f"format {artifact.format!r} is not declared in the profile")
    if profile.formats[artifact.format].channel_class != "container":
        raise EmitError(f"{path}: a result is written in a container format, not {artifact.format!r}")
    held_variables = sorted(str(name) for name in artifact.data.data_vars if not str(name).startswith(FIELD_PREFIX))
    if held_variables != sorted(set(artifact.variables)):
        raise EmitError(f"{path}: names the variables {sorted(artifact.variables)} and holds {held_variables}")
    missing = missing_origin_fields(origin)
    if missing:
        raise EmitError(f"{missing[0]}: a result states it and states none as empty, and it is not left out")
    module, attribute = profile.formats[artifact.format].writer.split(":")
    writer = getattr(import_module(module), attribute)

    try:
        registry = load_registry()
        steps = _check_result_steps(origin, registry)
        inputs = normalize_inputs(origin.inputs)
        products = [
            _product_summary(role, product.files, profile)
            for role, group in sorted(inputs.items())
            for product in group
        ]
        declared = declare_result(artifact.data, form=form)
        fields = {
            **declared,
            "code_identity": canonical_json(run_context.code_identity),
            "config_identity": canonical_json(run_context.config_identity),
            "value_versions": canonical_json(current_value_versions(steps, registry=registry)),
            "methods": canonical_json(_result_methods(steps, registry)),
            "periods": canonical_json(origin.periods),
            "left_out_periods": canonical_json(origin.left_out_periods),
            "limits": canonical_json(origin.limits),
        }
        record = build_result_record(
            path.name,
            fields=fields,
            products=products,
            form=form,
            volatile=run_context.volatile,
            directory=_writes_directory(writer),
        )
    except REFUSALS as exc:
        raise EmitError(f"{path}: {exc}") from exc

    writer_fields = {**record.fields, "result": RESULT_MARK_VALUE}
    if held_name is not None:
        return _write_under(artifact, path, held_name, record, writer, fields=writer_fields)
    with hold_name(path, "emit", replace=False) as held:
        return _write_under(artifact, path, held, record, writer, fields=writer_fields)


def emit(
    artifact: Artifact | Result,
    *,
    origin: FromParents | FromRequest | FromProducts,
    run_context: RunContext,
) -> Path:
    """Write `artifact` and its sidecar and return the artifact's path.

    Given a plain path, `emit` takes the name for the length of the write and refuses when a
    finished product stands under it. Given a `Held` name, the caller holds it already: a
    replacement is made when the hold asked for it and refused otherwise. A refusal raises
    `EmitError` and writes nothing.

    A `Result` is written from `FromProducts` alone, and a product from a parent or a request.
    """
    if isinstance(artifact, Result):
        if not isinstance(origin, FromProducts):
            raise EmitError(f"{Path(artifact.path)}: a result is written from products only")
        return _emit_result(artifact, origin, run_context)
    if isinstance(origin, FromProducts):
        raise EmitError(f"{Path(artifact.path)}: a product is written from parents or a request, not from products")
    profile = load_profile()
    path = Path(artifact.path)
    held_name = artifact.path if isinstance(artifact.path, Held) else None
    if held_name is None and os.path.lexists(path):
        raise EmitError(f"{path}: already exists")
    if artifact.product_class not in profile.classes:
        raise EmitError(f"class {artifact.product_class!r} is not declared in the profile")
    if artifact.format not in profile.formats:
        raise EmitError(f"format {artifact.format!r} is not declared in the profile")
    held_variables = sorted(str(name) for name in artifact.data.data_vars if not str(name).startswith(FIELD_PREFIX))
    if held_variables != sorted(set(artifact.variables)):
        raise EmitError(f"{path}: names the variables {sorted(artifact.variables)} and holds {held_variables}")
    _check_registered(origin)
    module, attribute = profile.formats[artifact.format].writer.split(":")
    writer = getattr(import_module(module), attribute)

    try:
        retrievals: list[Retrieval] = []
        records: list[ParentRecord] = []
        if isinstance(origin, FromRequest):
            source = Identity.from_source(origin.source, artifact.variables)
            if isinstance(origin.retrievals, str | bytes) or not isinstance(origin.retrievals, Sequence):
                raise EmitError(f"{path}: retrievals must be a list of retrievals")
            retrievals = list(origin.retrievals)
            if not retrievals or not all(isinstance(item, Retrieval) for item in retrievals):
                raise EmitError(f"{path}: a retrieval must be named")
            inputs: list[ParentRecord | Retrieval] = list(retrievals)
            parents = [Parent(source, artifact.extent, SOURCE_ROLE)]
            roots: list[Mapping[str, Any]] = []
        else:
            records, parents, roots = _read_parents(origin, profile)
            inputs = list(records)
        stated = _stated_days(origin)
        identity = derive(parents, origin.steps, variables=artifact.variables, extent=artifact.extent, profile=profile)
        # A value that is not yet worked out is looked for while it is written, not in a pass before.
        watches = (
            {name: ValueWatch(artifact.data[name]) for name in held_variables if artifact.data[name].chunks is not None}
            if profile.formats[artifact.format].channel_class == "container"
            else {}
        )
        declared = _declared_fields(artifact, roots, profile, watches.keys())
        _check_quantity_kinds(origin, artifact.variables, declared, roots, parents, records)
        _check_kind_units(artifact, identity, declared, profile)
        registry = load_registry()
        days = span_days(
            artifact.extent,
            position=_physical_fact(declared, "time_stamp_position"),
            timestep=_physical_fact(declared, "timestep"),
            profile=profile,
        )
        if days is not None:
            try:
                days = days_read(origin.steps, days, registry=registry)
            except (RegistryError, OptionRefused) as exc:
                raise EmitError(f"{path}: {exc}") from exc
        _check_lost_days(origin, stated, days, records, profile=profile)
        fields = {
            **identity.fields(),
            **declared,
            "requested_span": canonical_json(_normalize_extent(artifact.requested_extent, profile)),
            "retrieved_span": canonical_json(_normalize_extent(artifact.extent, profile)),
            "code_identity": canonical_json(run_context.code_identity),
            "config_identity": canonical_json(run_context.config_identity),
            "value_versions": canonical_json(_value_versions(origin, roots, identity, registry)),
            "source_files": canonical_json(source_files(retrievals, roots)),
            "lost_days": canonical_json(_lost_days_entries(stated)),
            "product_class": canonical_json(artifact.product_class),
        }
        record = build_record(
            path.name,
            fields=fields,
            inputs=inputs,
            volatile=run_context.volatile,
            directory=_writes_directory(writer),
            profile=profile,
        )
    except REFUSALS as exc:
        raise EmitError(f"{path}: {exc}") from exc

    data = _with_units(artifact.data, artifact.variables, declared)
    if watches:
        data = data.assign({name: watch.watched(data.variables[name]) for name, watch in watches.items()})
    artifact = replace(artifact, data=data)
    if held_name is not None:
        return _write_under(artifact, path, held_name, record, writer, watches=watches)
    with hold_name(path, "emit", replace=False) as held:
        return _write_under(artifact, path, held, record, writer, watches=watches)


def _time_with_offset(value: Any) -> datetime | None:
    """Return the ISO 8601 time of `value` when it states an offset, or None."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if stamp.utcoffset() is None else stamp


def _ended_sidecar(path: Path, facts: Mapping[str, str]) -> str | None:
    """Return the sidecar text of `path` with the end of its run added, or None when it holds both facts.

    `facts` holds `run_id`, `run_end` and `run_duration`. A refusal raises `EmitError` with the
    reason and without the path.
    """
    if not path.exists():
        raise EmitError("the file is missing")
    try:
        document = json.loads(path.with_name(path.name + SIDECAR_SUFFIX).read_text(encoding="utf-8"))
        entities = {entity["@id"]: entity for entity in document["@graph"]}
        recorded = {}
        for name in ("run_start", *facts):
            entity_id, term = volatile_place(name)
            entity = entities.get(entity_id, {})
            if term in entity:
                recorded[name] = entity[term]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise EmitError(f"its sidecar cannot be read: {exc}") from exc
    if "run_id" not in recorded:
        raise EmitError("its sidecar records no run_id")
    for name, value in facts.items():
        if name in recorded and recorded[name] != value:
            raise EmitError(f"its sidecar records {name} {recorded[name]!r}, not {value!r}")
    if "run_start" in recorded:
        start = _time_with_offset(recorded["run_start"])
        if start is None:
            raise EmitError(f"its run_start {recorded['run_start']!r} is not a time with an offset")
        if datetime.fromisoformat(facts["run_end"]) < start:
            raise EmitError(f"run_end {facts['run_end']!r} lies before its run_start {recorded['run_start']!r}")
    missing = {name: value for name, value in facts.items() if name not in recorded}
    if not missing:
        return None
    try:
        return canonical_json(with_volatile(document, missing))
    except (ValueError, TypeError, KeyError) as exc:
        raise EmitError(f"its sidecar cannot be read: {exc}") from exc


def stamp_run_end(paths: Iterable[str | Path], *, run_id: str, run_end: str, run_duration: str) -> tuple[Path, ...]:
    """Write the end and the duration of a run into the sidecars of the files that run wrote.

    `paths` names products, deliveries or results. A sidecar is stamped only when it records
    `run_id`. `run_end` is an ISO 8601 time with an offset that does not come before the recorded
    start of the run; end and duration are stored as given. The return value names the files whose
    sidecar changed, so a second call returns none and a call after a kill completes the rest.

    Every sidecar is checked first, and one refusal raises `EmitError` and changes nothing. A file
    that another run replaces during the call is left as it is, the others are stamped, and the
    `EmitError` raised at the end names it. No artifact is opened or written.
    """
    facts = {"run_id": run_id, "run_end": run_end, "run_duration": run_duration}
    for name, value in facts.items():
        if not isinstance(value, str) or not value:
            raise EmitError(f"{name}: must be a non-empty text, not {value!r}")
    if _time_with_offset(run_end) is None:
        raise EmitError(f"run_end: {run_end!r} is not an ISO 8601 time with an offset")

    pending: list[Path] = []
    refused: list[str] = []
    for path in map(Path, paths):
        try:
            if _ended_sidecar(path, facts) is not None:
                pending.append(path)
        except EmitError as exc:
            refused.append(f"{path}: {exc}")
    if refused:
        raise EmitError("no sidecar is changed: " + "; ".join(refused))

    stamped: list[Path] = []
    for path in pending:
        with hold_name(path, run_id) as held:
            try:
                text = _ended_sidecar(path, facts)
            except EmitError as exc:
                refused.append(f"{path}: {exc}")
                continue
            if text is None:
                continue
            sidecar_name = path.name + SIDECAR_SUFFIX
            held.new_dir.mkdir()
            staged = held.new_dir / sidecar_name
            staged.write_text(text, encoding="utf-8")
            os.replace(staged, path.with_name(sidecar_name))
            stamped.append(path)
    if refused:
        raise EmitError("not stamped, while the other files are: " + "; ".join(refused))
    return tuple(stamped)
