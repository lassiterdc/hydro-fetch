"""The form of a result, the mark of a result and what its record states.

A result holds numbers, tables, series and maps. It is no product and has no identity: it states
no source list, no step list and no span. The form lives in ``result.yaml`` with a version number
of its own, so a change to the form of results leaves the version of products alone. This module
opens and writes no artifact itself: the common reader hands it the record.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

import xarray as xr
import yaml

from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.container import FIELD_PREFIX, RESULT_MARK
from hydro_fetch.product.identity import Identity, MethodStep
from hydro_fetch.product.profile import Field, _parse_fields, _parse_version
from hydro_fetch.product.record import RESULT_PROFILE_URI, ROOT_ID
from hydro_fetch.product.schema import _check_marker

__all__ = [
    "RESULT_PROFILE_URI",
    "RESULT_PATH",
    "Method",
    "ProductFile",
    "ProductFiles",
    "ProductInRole",
    "Result",
    "ResultError",
    "ResultForm",
    "FromProducts",
    "check_result_version",
    "declare_result",
    "is_result_file",
    "is_result_record",
    "left_out_periods",
    "limits",
    "load_result_form",
    "methods",
    "missing_origin_fields",
    "normalize_inputs",
    "periods",
    "products_by_role",
]

RESULT_PATH = Path(__file__).with_name("result.yaml")
RESULT_PROFILE_PREFIX = RESULT_PROFILE_URI + "/"
RESULT_MARK_VALUE = canonical_json(True)
OPTIONAL_PHYSICAL = ("timestep", "timezone", "crs", "time_stamp_position", "datum")
ORIGIN_REQUIRED = ("periods", "left_out_periods", "limits")
VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)$")
_REQUIRED = object()


class ResultError(ValueError):
    """A result is malformed, does not follow the form, or is read as a result it is not."""


@dataclass(frozen=True)
class ResultForm:
    """The validated form of a result: its version and the facts every result states."""

    version: str
    fields: Mapping[str, Field]

    def fields_in(self, group: str) -> tuple[str, ...]:
        """Return the names of the fields declared in `group`, in form order."""
        return tuple(name for name, entry in self.fields.items() if entry.group == group)


def _read_form(path: Path) -> ResultForm:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ResultError(f"result form {path}: cannot read: {exc}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ResultError(f"result form {path}: invalid YAML: {exc}") from exc
    if not isinstance(raw, Mapping) or set(raw) != {"version", "fields"}:
        raise ResultError(f"result form {path}: must hold a version and fields")
    try:
        return ResultForm(version=_parse_version(raw["version"]), fields=_parse_fields(raw["fields"]))
    except ValueError as exc:
        raise ResultError(f"result form {path}: {exc}") from exc


@cache
def _load_cached(path_text: str) -> ResultForm:
    return _read_form(Path(path_text))


def load_result_form(path: str | Path | None = None) -> ResultForm:
    """Load and validate ``result.yaml`` once per process and return the cached form.

    `path` defaults to the form shipped beside this module. A malformed entry raises
    `ResultError` naming the entry at fault.
    """
    target = RESULT_PATH if path is None else Path(path).resolve()
    return _load_cached(str(target))


# The mark of a result.


def is_result_file(data: xr.Dataset) -> bool:
    """Whether the opened artifact carries the scalar `hf_result` mark of a result."""
    return RESULT_MARK in data.variables


def _root(document: Mapping[str, Any]) -> Mapping[str, Any] | None:
    graph = document.get("@graph") if isinstance(document, Mapping) else None
    if not isinstance(graph, Sequence) or isinstance(graph, str | bytes):
        return None
    return next((entity for entity in graph if isinstance(entity, Mapping) and entity.get("@id") == ROOT_ID), None)


def _result_profile_id(document: Mapping[str, Any]) -> str | None:
    root = _root(document)
    if root is None:
        return None
    declared = root.get("conformsTo")
    identifier = declared.get("@id") if isinstance(declared, Mapping) else None
    if isinstance(identifier, str) and identifier.startswith(RESULT_PROFILE_PREFIX):
        return identifier
    return None


def is_result_record(document: Mapping[str, Any]) -> bool:
    """Whether a record states that the file it describes is a result."""
    return _result_profile_id(document) is not None


def check_result_version(document: Mapping[str, Any], *, form: ResultForm | None = None) -> None:
    """Refuse a result record of another major version; the message names both versions."""
    form = form or load_result_form()
    identifier = _result_profile_id(document)
    if identifier is None:
        raise ResultError("its record conforms to no result form")
    entities = {entity.get("@id"): entity for entity in document.get("@graph", ()) if isinstance(entity, Mapping)}
    entity = entities.get(identifier)
    version = entity.get("version") if isinstance(entity, Mapping) else None
    match = VERSION_PATTERN.match(version) if isinstance(version, str) else None
    if match is None or match.group(1) != form.version.partition(".")[0]:
        raise ResultError(f"its record follows result form version {version!r}, which {form.version} cannot read")


# What a record states.


@dataclass(frozen=True)
class ProductFile:
    """One file of a product a result read: its name and the digest of its payload."""

    name: str
    digest: str


@dataclass(frozen=True)
class ProductInRole:
    """One product a result read, in the role it played: its files, identity and whole records."""

    files: tuple[ProductFile, ...]
    identity: Identity | None
    records: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class Method:
    """One method a result states: its option, all settings, its value version and what it made."""

    decision: str
    option: str
    settings: Mapping[str, Any]
    value_version: str | None
    produces: tuple[str, ...]


def _field(document: Mapping[str, Any], name: str) -> Any:
    root = _root(document)
    if root is None:
        raise ResultError("a record handed to result has no root entity")
    if name not in root:
        raise ResultError(f"a result record states no {name!r} field")
    try:
        return json.loads(root[name])
    except (TypeError, ValueError) as exc:
        raise ResultError(f"a result record holds no readable {name!r} field: {exc}") from exc


def products_by_role(document: Mapping[str, Any]) -> Mapping[str, tuple[ProductInRole, ...]]:
    """Return the products a result read, by role."""
    raw = _field(document, "products")
    try:
        return MappingProxyType(
            {
                role: tuple(
                    ProductInRole(
                        files=tuple(ProductFile(file["name"], file["digest"]) for file in entry["files"]),
                        identity=None
                        if entry.get("identity") is None
                        else Identity.from_fields(entry["identity"]["source_list"], entry["identity"]["step_list"]),
                        records=tuple(entry.get("records", ())),
                    )
                    for entry in entries
                )
                for role, entries in raw.items()
            }
        )
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ResultError(f"a result record holds unreadable products: {exc}") from exc


def methods(document: Mapping[str, Any]) -> tuple[Method, ...]:
    """Return the methods of a result, in the order they were applied."""
    raw = _field(document, "methods")
    try:
        return tuple(
            Method(
                decision=entry["decision"],
                option=entry["option"],
                settings=entry["settings"],
                value_version=entry.get("value_version"),
                produces=tuple(entry.get("produces", ())),
            )
            for entry in raw
        )
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ResultError(f"a result record holds unreadable methods: {exc}") from exc


def periods(document: Mapping[str, Any]) -> Any:
    """Return the periods a result states, as they were given."""
    return _field(document, "periods")


def left_out_periods(document: Mapping[str, Any]) -> Any:
    """Return the left-out periods a result states, as they were given."""
    return _field(document, "left_out_periods")


def limits(document: Mapping[str, Any]) -> Any:
    """Return the limits a result states, as they were given."""
    return _field(document, "limits")


# What a caller hands to emit.


@dataclass(frozen=True)
class ProductFiles:
    """The files that hold one product read by a result."""

    files: Sequence[str | Path]

    def __post_init__(self) -> None:
        files = self.files
        if isinstance(files, str | bytes | Path):
            files = (files,)
        elif isinstance(files, Sequence):
            files = tuple(files)
        else:
            raise ResultError(f"a product names its files as a sequence of paths, not {type(files).__name__}")
        for item in files:
            if isinstance(item, bytes) or not isinstance(item, str | Path) or not str(item):
                raise ResultError(f"a product file must be a path, not {item!r}")
        if not files:
            raise ResultError("a product names at least one file")
        object.__setattr__(self, "files", files)


@dataclass(frozen=True)
class Result:
    """The data of a result to write, where it goes, as what, and the variables it holds."""

    data: xr.Dataset
    path: str | Path
    format: str
    variables: Sequence[str]


@dataclass(frozen=True)
class FromProducts:
    """The origin of a result: the products read by role, the methods, periods and limits.

    `steps` are the methods in order, each a `MethodStep` with the variables it made. `periods`,
    `left_out_periods` and `limits` are stated as the resolved request gives them; each may be
    empty and none may be left out.
    """

    inputs: Mapping[str, Any]
    steps: Sequence[MethodStep]
    periods: Any = _REQUIRED
    left_out_periods: Any = _REQUIRED
    limits: Any = _REQUIRED


def missing_origin_fields(origin: FromProducts) -> list[str]:
    """Return the names of the period and limit statements `origin` left out."""
    return [name for name in ORIGIN_REQUIRED if getattr(origin, name) is _REQUIRED]


def normalize_inputs(inputs: Any) -> dict[str, tuple[ProductFiles, ...]]:
    """Return the products by role as tuples of `ProductFiles`, refusing a malformed mapping.

    A result names the products it read by role, so no role is empty and at least one role holds
    a product.
    """
    if not isinstance(inputs, Mapping) or not inputs:
        raise ResultError("inputs: a result names at least one product in a role")
    out: dict[str, tuple[ProductFiles, ...]] = {}
    for role, value in inputs.items():
        if not isinstance(role, str) or not role:
            raise ResultError(f"inputs: role {role!r} must be a non-empty name")
        if isinstance(value, ProductFiles | str | Path):
            items: list[Any] = [value]
        elif isinstance(value, Sequence) and not isinstance(value, bytes):
            items = list(value)
        else:
            raise ResultError(f"inputs[{role!r}]: must be a list of products")
        products: list[ProductFiles] = []
        for item in items:
            if isinstance(item, ProductFiles):
                products.append(item)
            elif isinstance(item, str | Path) and not isinstance(item, bytes):
                products.append(ProductFiles((item,)))
            elif isinstance(item, Sequence) and not isinstance(item, bytes):
                products.append(ProductFiles(tuple(item)))
            else:
                raise ResultError(f"inputs[{role!r}]: a product must hold its files, not {item!r}")
        if not products:
            raise ResultError(f"inputs[{role!r}]: a role names at least one product")
        out[role] = tuple(products)
    return out


def _plain_value(name: str, found: Mapping[str, Any], allowed: tuple[str, ...]) -> Any:
    distinct = {canonical_json(value): value for value in found.values()}
    value: Any = next(iter(distinct.values())) if len(distinct) == 1 else dict(found)
    if allowed:
        values = value.values() if isinstance(value, Mapping) else (value,)
        for item in values:
            if item not in allowed:
                raise ResultError(f"{name}: {item!r} is not one of {', '.join(allowed)}")
    return value


def declare_result(data: xr.Dataset, *, form: ResultForm | None = None) -> dict[str, str]:
    """Check a result's data against the result form and serialize its physical facts.

    A variable of numbers states its unit and how a missing value is marked; the message of a
    refusal names the variable. Time step, time zone, coordinate system, position of the time
    stamps and datum are stated where a variable has them and are never asked for.
    """
    form = form or load_result_form()
    names = [str(name) for name in data.data_vars if not str(name).startswith(FIELD_PREFIX)]
    if not names:
        raise ResultError("a result holds at least one data variable")
    units: dict[str, str] = {}
    for name in names:
        variable = data[name]
        _check_marker(name, variable)
        if variable.dtype.kind in "iufc":
            unit = variable.attrs.get("units")
            if not isinstance(unit, str) or not unit.strip():
                raise ResultError(f"{name}: a variable of numbers states its unit")
            units[name] = unit
    out: dict[str, str] = {}
    if units:
        out["units"] = canonical_json(units)
    optional = [name for name in OPTIONAL_PHYSICAL if name in form.fields]
    candidates = [*names, *(str(name) for name in data.coords)]
    for field_name in optional:
        found: dict[str, Any] = {}
        for name in candidates:
            value = data[name].attrs.get(field_name)
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            found[name] = value
        if not found:
            continue
        value = _plain_value(field_name, found, form.fields[field_name].values)
        out[field_name] = canonical_json(value)
    return out
