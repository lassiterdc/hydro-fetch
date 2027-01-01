"""The versioned product profile: load and validate ``profile.yaml`` once per process."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from shapely.geometry import shape as shapely_shape
from shapely.geometry.base import BaseGeometry

__all__ = [
    "CHANNEL_CLASSES",
    "DETERMINISM",
    "EXTENT_KINDS",
    "GROUPS",
    "PHYSICAL_STATUSES",
    "PROFILE_PATH",
    "RELATIONS",
    "SUBSUMPTION",
    "AxisRole",
    "ClassEntry",
    "Field",
    "FormatEntry",
    "Profile",
    "ProfileError",
    "extent_contains",
    "load",
    "load_profile",
]

PROFILE_PATH = Path(__file__).with_name("profile.yaml")

VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)$")
IMPORT_PATH_PATTERN = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*$")

GROUPS = ("core", "physical", "extension", "volatile")
DETERMINISM = ("deterministic", "volatile")
SUBSUMPTION = ("exact", "contains", "not_compared")
RELATIONS = ("exact", "contains", "not_compared")
EXTENT_KINDS = ("interval", "labels", "area")
PHYSICAL_STATUSES = ("required", "optional", "not_applicable")
CHANNEL_CLASSES = ("container", "comment", "sidecar_only")

PART_KEYS = ("version", "fields", "axis_roles", "classes", "formats")


class ProfileError(ValueError):
    """A profile entry is missing, malformed or outside its declared vocabulary."""


@dataclass(frozen=True)
class Field:
    """One record field with its group and its two classifications.

    A field with `carried` false is never taken from a parent, so a new artifact must state it.
    """

    name: str
    group: str
    determinism: str
    subsumption: str
    text: str
    values: tuple[str, ...] = ()
    carried: bool = True


@dataclass(frozen=True)
class AxisRole:
    """One axis role: its borrowed standard name, its extent kind and its relation."""

    name: str
    standard_name: str | None
    extent_kind: str
    relation: str


@dataclass(frozen=True)
class ClassEntry:
    """One product class: its geometry, axes, extension fields and physical statuses."""

    name: str
    geometry: str
    axes: tuple[str, ...]
    extension_fields: tuple[str, ...]
    physical: Mapping[str, str]
    text: str


@dataclass(frozen=True)
class FormatEntry:
    """One format: its channel class and the import paths of its writer and reader."""

    name: str
    channel_class: str
    writer: str
    reader: str
    text: str


@dataclass(frozen=True)
class Profile:
    """The validated profile, with every field, axis role, class and format as data."""

    version: str
    fields: Mapping[str, Field]
    axis_roles: Mapping[str, AxisRole]
    classes: Mapping[str, ClassEntry]
    formats: Mapping[str, FormatEntry]

    def fields_in(self, group: str) -> tuple[str, ...]:
        """Return the names of the fields declared in `group`, in profile order."""
        return tuple(name for name, field in self.fields.items() if field.group == group)

    def status(self, class_name: str, field_name: str) -> str:
        """Return the physical status of `field_name` for the product class `class_name`."""
        return self.classes[class_name].physical[field_name]


def _entry_text(entry: str) -> str:
    return entry if entry else "profile"


def _require_mapping(value: Any, entry: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ProfileError(f"{entry}: expected a mapping, got {type(value).__name__}")
    return value


def _require_keys(
    mapping: Mapping[str, Any], expected: tuple[str, ...], entry: str, optional: tuple[str, ...] = ()
) -> None:
    missing = [key for key in expected if key not in mapping]
    if missing:
        raise ProfileError(f"{entry}: missing {', '.join(missing)}")
    allowed = expected + optional
    extra = sorted(str(key) for key in mapping if key not in allowed)
    if extra:
        raise ProfileError(f"{entry}: unknown key(s) {', '.join(extra)}")


def _require_member(value: Any, allowed: tuple[str, ...], label: str, entry: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ProfileError(f"{entry}: unknown {label} {value!r}; expected one of {', '.join(allowed)}")
    return value


def _require_text(value: Any, label: str, entry: str) -> str:
    if not isinstance(value, str) or not value:
        raise ProfileError(f"{entry}: {label} must be a non-empty string")
    return value


def _parse_version(value: Any) -> str:
    text = _require_text(value, "version", "version")
    if not VERSION_PATTERN.match(text):
        raise ProfileError(f"version: {text!r} is not MAJOR.MINOR")
    return text


def _parse_fields(raw: Any) -> Mapping[str, Field]:
    mapping = _require_mapping(raw, "fields")
    out: dict[str, Field] = {}
    for name, value in mapping.items():
        entry = f"fields.{name}"
        body = _require_mapping(value, entry)
        _require_keys(body, ("text", "group", "determinism", "subsumption"), entry, optional=("values", "carried"))
        values: tuple[str, ...] = ()
        if "values" in body:
            values = _parse_name_list(body["values"], "values", entry)
            if not values:
                raise ProfileError(f"{entry}: values must name at least one value")
        carried = body.get("carried", True)
        if not isinstance(carried, bool):
            raise ProfileError(f"{entry}: carried must be true or false")
        out[name] = Field(
            name=name,
            group=_require_member(body["group"], GROUPS, "group", entry),
            determinism=_require_member(body["determinism"], DETERMINISM, "determinism", entry),
            subsumption=_require_member(body["subsumption"], SUBSUMPTION, "subsumption", entry),
            text=_require_text(body["text"], "text", entry),
            values=values,
            carried=carried,
        )
    return MappingProxyType(out)


def _parse_axis_roles(raw: Any) -> Mapping[str, AxisRole]:
    mapping = _require_mapping(raw, "axis_roles")
    out: dict[str, AxisRole] = {}
    for name, value in mapping.items():
        entry = f"axis_roles.{name}"
        body = _require_mapping(value, entry)
        _require_keys(body, ("standard_name", "extent_kind", "relation"), entry)
        standard_name = body["standard_name"]
        if standard_name is not None:
            standard_name = _require_text(standard_name, "standard_name", entry)
        out[name] = AxisRole(
            name=name,
            standard_name=standard_name,
            extent_kind=_require_member(body["extent_kind"], EXTENT_KINDS, "extent kind", entry),
            relation=_require_member(body["relation"], RELATIONS, "relation", entry),
        )
    return MappingProxyType(out)


def _parse_name_list(value: Any, label: str, entry: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ProfileError(f"{entry}: {label} must be a list of names")
    if len(set(value)) != len(value):
        raise ProfileError(f"{entry}: {label} repeats a name")
    return tuple(value)


def _parse_classes(
    raw: Any,
    fields: Mapping[str, Field],
    axis_roles: Mapping[str, AxisRole],
) -> Mapping[str, ClassEntry]:
    mapping = _require_mapping(raw, "classes")
    physical_fields = tuple(name for name, field in fields.items() if field.group == "physical")
    extension_fields = {name for name, field in fields.items() if field.group == "extension"}
    out: dict[str, ClassEntry] = {}
    for name, value in mapping.items():
        entry = f"classes.{name}"
        body = _require_mapping(value, entry)
        _require_keys(body, ("text", "geometry", "axes", "extension_fields", "physical"), entry)
        geometry = _require_text(body["geometry"], "geometry", entry)
        axes = _parse_name_list(body["axes"], "axes", entry)
        for axis in axes:
            if axis not in axis_roles:
                raise ProfileError(f"{entry}: axis {axis!r} is not a declared axis role")
        extensions = _parse_name_list(body["extension_fields"], "extension_fields", entry)
        for field_name in extensions:
            if field_name not in fields:
                raise ProfileError(f"{entry}: extension field {field_name!r} is not a declared field")
            if field_name not in extension_fields:
                raise ProfileError(f"{entry}: extension field {field_name!r} is not declared in the extension group")
        physical = _require_mapping(body["physical"], f"{entry}.physical")
        missing = [field_name for field_name in physical_fields if field_name not in physical]
        if missing:
            raise ProfileError(f"{entry}.physical: missing status for {', '.join(missing)}")
        extra = sorted(str(field_name) for field_name in physical if field_name not in physical_fields)
        if extra:
            raise ProfileError(f"{entry}.physical: unknown physical field(s) {', '.join(extra)}")
        statuses = {
            field_name: _require_member(
                physical[field_name], PHYSICAL_STATUSES, "status", f"{entry}.physical.{field_name}"
            )
            for field_name in physical_fields
        }
        out[name] = ClassEntry(
            name=name,
            geometry=geometry,
            axes=axes,
            extension_fields=extensions,
            physical=MappingProxyType(statuses),
            text=_require_text(body["text"], "text", entry),
        )
    return MappingProxyType(out)


def _parse_formats(raw: Any) -> Mapping[str, FormatEntry]:
    mapping = _require_mapping(raw, "formats")
    out: dict[str, FormatEntry] = {}
    for name, value in mapping.items():
        entry = f"formats.{name}"
        body = _require_mapping(value, entry)
        _require_keys(body, ("text", "channel_class", "writer", "reader"), entry)
        writer = _require_text(body["writer"], "writer import path", entry)
        reader = _require_text(body["reader"], "reader import path", entry)
        for label, path in (("writer", writer), ("reader", reader)):
            if not IMPORT_PATH_PATTERN.match(path):
                raise ProfileError(f"{entry}: {label} import path {path!r} is not module:attribute")
        out[name] = FormatEntry(
            name=name,
            channel_class=_require_member(body["channel_class"], CHANNEL_CLASSES, "channel class", entry),
            writer=writer,
            reader=reader,
            text=_require_text(body["text"], "text", entry),
        )
    return MappingProxyType(out)


def _validate(raw: Any) -> Profile:
    if not isinstance(raw, Mapping):
        raise ProfileError(f"{_entry_text('profile')}: top level must be a mapping")
    _require_keys(raw, PART_KEYS, "profile")
    fields = _parse_fields(raw["fields"])
    axis_roles = _parse_axis_roles(raw["axis_roles"])
    classes = _parse_classes(raw["classes"], fields, axis_roles)
    formats = _parse_formats(raw["formats"])
    return Profile(
        version=_parse_version(raw["version"]),
        fields=fields,
        axis_roles=axis_roles,
        classes=classes,
        formats=formats,
    )


def _read_profile(path: Path) -> Profile:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"profile {path}: cannot read: {exc}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProfileError(f"profile {path}: invalid YAML: {exc}") from exc
    return _validate(raw)


@cache
def _load_cached(path_text: str) -> Profile:
    return _read_profile(Path(path_text))


def load_profile(path: str | Path | None = None) -> Profile:
    """Load and validate `profile.yaml` once per process and return the cached profile.

    `path` defaults to the profile shipped beside this module. A malformed entry raises
    `ProfileError` naming the entry at fault.
    """
    target = PROFILE_PATH if path is None else Path(path).resolve()
    return _load_cached(str(target))


load = load_profile


def _area_geometry(extent: Any, entry: str) -> tuple[Any, Any]:
    body = _require_mapping(extent, entry)
    _require_keys(body, ("crs", "geometry"), entry)
    crs = _require_text(body["crs"], "crs", entry)
    geometry = body["geometry"]
    if isinstance(geometry, BaseGeometry):
        return crs, geometry
    if not isinstance(geometry, Mapping):
        raise ProfileError(f"{entry}: geometry must be a GeoJSON mapping or a shapely geometry")
    try:
        polygon = shapely_shape(dict(geometry))
    except Exception as exc:  # shapely raises several error types for malformed geometry
        raise ProfileError(f"{entry}: geometry cannot be read: {exc}") from exc
    return crs, polygon


def extent_contains(kind: str, outer: Any, inner: Any) -> bool:
    """Whether extent `outer` covers extent `inner` for the closed extent kind `kind`.

    Interval extents are ``(low, high)`` pairs. Labels extents are collections of labels. Area
    extents are ``{"crs": name, "geometry": geojson}`` mappings and are compared with shapely.
    """
    if kind not in EXTENT_KINDS:
        raise ProfileError(f"extent kind {kind!r} is not one of {', '.join(EXTENT_KINDS)}")
    if kind == "interval":
        try:
            outer_low, outer_high = outer
            inner_low, inner_high = inner
        except (TypeError, ValueError) as exc:
            raise ProfileError(f"interval extent {kind!r} must be a (low, high) pair") from exc
        return bool(outer_low <= inner_low and inner_high <= outer_high)
    if kind == "labels":
        try:
            return set(inner) <= set(outer)
        except TypeError as exc:
            raise ProfileError("labels extent must be a collection of hashable labels") from exc
    outer_crs, outer_polygon = _area_geometry(outer, "outer area extent")
    inner_crs, inner_polygon = _area_geometry(inner, "inner area extent")
    return bool(outer_crs == inner_crs and outer_polygon.covers(inner_polygon))
