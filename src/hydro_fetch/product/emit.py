"""The one write path: merge, validate, record and write an artifact with its sidecar.

`emit` reads no configuration and no log. What it records comes from the artifact, its origin,
the run context and the records its parents carry. The artifact and its sidecar are written under
temporary names beside the target, and the sidecar is renamed first, so an artifact that exists
has its sidecar.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from functools import cache
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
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
from hydro_fetch.product.options import SUPPORTED, load_registry
from hydro_fetch.product.profile import Profile, load_profile
from hydro_fetch.product.projection import ProjectionError, read_parent
from hydro_fetch.product.record import SIDECAR_SUFFIX, ParentRecord, RecordError, Retrieval, build_record
from hydro_fetch.product.schema import NOT_APPLICABLE, SchemaError, declare
from hydro_fetch.product.transform import Disposition, TransformError, identity_map

__all__ = [
    "Artifact",
    "EmitError",
    "FromParents",
    "FromRequest",
    "ParentArtifact",
    "RunContext",
    "emit",
]

SOURCE_ROLE = "source"
REFUSALS = (
    CanonicalJSONError,
    ContainerError,
    IdentityError,
    ProjectionError,
    RecordError,
    SchemaError,
    TransformError,
)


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
    path: str | Path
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
    """The origin of a derived artifact: its parents and the steps applied to them, in order."""

    parents: Sequence[ParentArtifact]
    steps: Sequence[MethodStep] = ()


@dataclass(frozen=True)
class FromRequest:
    """The origin of retrieved data: the source, the retrieval event and the steps applied."""

    source: SourceEntry
    retrieval: Retrieval
    steps: Sequence[MethodStep] = ()


@dataclass(frozen=True)
class RunContext:
    """The facts of the emitting run, supplied once per process.

    `volatile` holds values of the profile's volatile fields; they reach the sidecar only.
    """

    code_identity: str
    config_identity: str
    volatile: Mapping[str, Any] = field(default_factory=dict)


def _check_registered(origin: FromParents | FromRequest) -> None:
    """Refuse a new step or a source that the registry does not list as supported."""
    registry = load_registry()
    for step in origin.steps:
        decision = registry.decisions.get(step.decision)
        option = None if decision is None else decision.options.get(step.option)
        if option is None or option.state != SUPPORTED:
            raise EmitError(f"step {step.decision}={step.option}: not registered as a supported option")
    if isinstance(origin, FromRequest):
        dataset = registry.datasets.get(origin.source.dataset)
        if dataset is None or dataset.state != SUPPORTED:
            raise EmitError(f"source {origin.source.dataset!r}: not registered as a supported dataset")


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


def _declared_fields(artifact: Artifact, roots: Sequence[Mapping[str, Any]], profile: Profile) -> dict[str, str]:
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

    out = declare(artifact.data, artifact.product_class, physical, profile=profile)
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


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        with suppress(FileNotFoundError):
            path.unlink()


def emit(artifact: Artifact, *, origin: FromParents | FromRequest, run_context: RunContext) -> Path:
    """Write `artifact` and its sidecar and return the artifact's path.

    The target must not exist. A refusal raises `EmitError` and writes nothing.
    """
    profile = load_profile()
    path = Path(artifact.path)
    if os.path.lexists(path):
        raise EmitError(f"{path}: already exists")
    if artifact.product_class not in profile.classes:
        raise EmitError(f"class {artifact.product_class!r} is not declared in the profile")
    if artifact.format not in profile.formats:
        raise EmitError(f"format {artifact.format!r} is not declared in the profile")
    held = sorted(str(name) for name in artifact.data.data_vars if not str(name).startswith(FIELD_PREFIX))
    if held != sorted(set(artifact.variables)):
        raise EmitError(f"{path}: names the variables {sorted(artifact.variables)} and holds {held}")
    _check_registered(origin)
    module, attribute = profile.formats[artifact.format].writer.split(":")
    writer = getattr(import_module(module), attribute)

    token = uuid.uuid4().hex
    staged = path.with_name(f".{token}.tmp")
    staged_sidecar = path.with_name(f".{token}{SIDECAR_SUFFIX}.tmp")
    try:
        try:
            if isinstance(origin, FromRequest):
                source = Identity.from_source(origin.source, artifact.variables)
                inputs: list[ParentRecord | Retrieval] = [origin.retrieval]
                parents = [Parent(source, artifact.extent, SOURCE_ROLE)]
                roots: list[Mapping[str, Any]] = []
            else:
                records, parents, roots = _read_parents(origin, profile)
                inputs = list(records)
            identity = derive(
                parents, origin.steps, variables=artifact.variables, extent=artifact.extent, profile=profile
            )
            fields = {
                **identity.fields(),
                **_declared_fields(artifact, roots, profile),
                "requested_span": canonical_json(_normalize_extent(artifact.requested_extent, profile)),
                "retrieved_span": canonical_json(_normalize_extent(artifact.extent, profile)),
                "code_identity": canonical_json(run_context.code_identity),
                "config_identity": canonical_json(run_context.config_identity),
            }
            record = build_record(
                path.name,
                fields=fields,
                inputs=inputs,
                volatile=run_context.volatile,
                directory=_writes_directory(writer),
                profile=profile,
            )
            writer(artifact.data, staged, fields=record.fields, record=record.in_band())
        except REFUSALS as exc:
            raise EmitError(f"{path}: {exc}") from exc
        staged_sidecar.write_text(record.sidecar(), encoding="utf-8")
        os.replace(staged_sidecar, path.with_name(path.name + SIDECAR_SUFFIX))
        os.replace(staged, path)
    finally:
        _remove(staged)
        _remove(staged_sidecar)
    return path
