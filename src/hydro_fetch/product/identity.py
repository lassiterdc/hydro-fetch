"""Product identity: a source list and a step list, merged, marked and read back from an artifact.

An entry is *final* when it directly produced data in the artifact. A final entry names the
variables it covers and, where it covers only part of the artifact along an axis, its ranges on
that axis. Extents and ranges follow the profile's extent kinds. Interval bounds are JSON values
that order under ``<=`` (timestamps in one fixed ISO 8601 form), and adjacent intervals share a
bound.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from shapely.geometry import mapping as geojson_mapping
from shapely.geometry import shape as geojson_shape
from shapely.ops import unary_union

from hydro_fetch.markers import promotable
from hydro_fetch.product.canonical import canonical_bytes, canonical_json
from hydro_fetch.product.container import FIELD_PREFIX, RESULT_MARK, open_artifact
from hydro_fetch.product.profile import Profile, extent_contains, load_profile

__all__ = [
    "Final",
    "History",
    "Identity",
    "IdentityError",
    "MethodStep",
    "Parent",
    "SourceEntry",
    "derive",
    "history",
    "merge",
    "reconstruct_identity",
]

KEY_LENGTH = 16
CHAIN_ROLE = "input"
SOURCE_LIST = "source_list"
STEP_LIST = "step_list"


class IdentityError(ValueError):
    """An identity is inconsistent, or a merge cannot be recorded without overstating coverage."""


def _plain(value: Any) -> Any:
    """Return `value` as the JSON data it reads back as."""
    try:
        return json.loads(canonical_json(value))
    except ValueError as exc:
        raise IdentityError(f"value {value!r} is not JSON data: {exc}") from exc


def _names(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def _key(content: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(content)).hexdigest()[:KEY_LENGTH]


@dataclass(frozen=True)
class Final:
    """The variables a final entry covers and its ranges per axis role; no range means all of it."""

    variables: tuple[str, ...]
    ranges: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "variables", _names(self.variables))
        object.__setattr__(self, "ranges", _plain(dict(self.ranges)))


@dataclass(frozen=True)
class SourceEntry:
    """One source dataset, its version and how its data arose."""

    dataset: str
    version: str
    arose: str
    final: Final | None = None

    def content(self) -> dict[str, Any]:
        """Return the keyed content of the entry."""
        return {"dataset": self.dataset, "version": self.version, "arose": self.arose}

    @property
    def key(self) -> str:
        """The key of the entry, computed from its keyed content."""
        return _key(self.content())


@dataclass(frozen=True)
class MethodStep:
    """One methodological choice: the option, its settings, its inputs by role and what it produces.

    `uses` maps a variable the step makes to the input variable it reads in each role. It is not
    recorded and is no part of the step's key, so no identity changes.
    """

    decision: str
    option: str
    settings: Mapping[str, Any] = field(default_factory=dict)
    inputs: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    produces: tuple[str, ...] = ()
    final: Final | None = None
    uses: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "settings", _plain(dict(self.settings)))
        object.__setattr__(self, "inputs", {role: _names(keys) for role, keys in self.inputs.items()})
        object.__setattr__(self, "produces", _names(self.produces))
        object.__setattr__(
            self,
            "uses",
            {
                str(name): {str(role): str(source) for role, source in roles.items()}
                for name, roles in self.uses.items()
            },
        )

    def content(self) -> dict[str, Any]:
        """Return the keyed content of the entry: `produces` and the final mark are not part of it."""
        return {
            "decision": self.decision,
            "option": self.option,
            "settings": self.settings,
            "inputs": self.inputs,
        }

    @property
    def key(self) -> str:
        """The key of the step, computed from its keyed content."""
        return _key(self.content())


Entry = SourceEntry | MethodStep


def _entry_dict(entry: Entry) -> dict[str, Any]:
    out = {"key": entry.key, **entry.content()}
    if isinstance(entry, MethodStep):
        out["produces"] = entry.produces
    out["final"] = None if entry.final is None else {"variables": entry.final.variables, "ranges": entry.final.ranges}
    return out


def _parse_entry(kind: type[Entry], raw: Mapping[str, Any]) -> Entry:
    try:
        body = dict(raw)
        key = body.pop("key")
        final = body.pop("final")
        entry = kind(**body, final=None if final is None else Final(**final))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise IdentityError(f"malformed {kind.__name__}: {exc}") from exc
    if entry.key != key:
        raise IdentityError(f"{kind.__name__} key {key!r} does not match its content")
    return entry


@dataclass(frozen=True)
class Identity:
    """The two keyed lists: sources ordered by key, steps after their inputs with ties by key."""

    sources: tuple[SourceEntry, ...] = ()
    steps: tuple[MethodStep, ...] = ()

    @classmethod
    def from_source(cls, source: SourceEntry, variables: Iterable[str]) -> Identity:
        """Return the identity of freshly retrieved data: `source` is final for `variables`."""
        return cls(sources=(replace(source, final=Final(tuple(variables))),))

    @classmethod
    def from_fields(cls, source_list: str, step_list: str) -> Identity:
        """Return the identity held by the two serialized lists, checking every key."""
        try:
            sources = json.loads(source_list)
            steps = json.loads(step_list)
        except (TypeError, ValueError) as exc:
            raise IdentityError(f"identity list is not JSON: {exc}") from exc
        return cls(
            sources=tuple(_parse_entry(SourceEntry, raw) for raw in sources),
            steps=tuple(_parse_entry(MethodStep, raw) for raw in steps),
        )

    @property
    def entries(self) -> tuple[Entry, ...]:
        """The source entries followed by the method steps."""
        return (*self.sources, *self.steps)

    def fields(self) -> dict[str, str]:
        """Return the two lists as canonical JSON text, keyed by their record field names."""
        return {
            SOURCE_LIST: canonical_json([_entry_dict(entry) for entry in self.sources]),
            STEP_LIST: canonical_json([_entry_dict(entry) for entry in self.steps]),
        }


@dataclass(frozen=True)
class Parent:
    """One input of a derivation: its identity, its extent per axis role and the role it plays."""

    identity: Identity
    extent: Mapping[str, Any] = field(default_factory=dict)
    role: str = CHAIN_ROLE


@dataclass(frozen=True)
class History:
    """The entries behind a request, or the part of the request that nothing covers."""

    sources: tuple[SourceEntry, ...] = ()
    steps: tuple[MethodStep, ...] = ()
    uncovered: Mapping[str, Any] | None = None

    @property
    def covered(self) -> bool:
        """Whether the entries cover the whole request."""
        return self.uncovered is None


# Extent arithmetic. A list of ranges on one axis holds values of that axis role's extent kind.


def _kind(profile: Profile, axis: str) -> str:
    if axis not in profile.axis_roles:
        raise IdentityError(f"axis role {axis!r} is not declared in the profile")
    return profile.axis_roles[axis].extent_kind


def _normalize_extent(extent: Mapping[str, Any], profile: Profile) -> dict[str, Any]:
    out = {}
    for axis, value in extent.items():
        kind = _kind(profile, axis)
        try:
            if kind == "labels":
                value = sorted(set(value))
            elif kind == "interval":
                low, high = value
                if not low <= high:
                    raise IdentityError(f"{axis}: interval {value!r} ends before it starts")
            elif not isinstance(value["geometry"], Mapping):
                value = {"crs": value["crs"], "geometry": geojson_mapping(value["geometry"])}
        except (TypeError, ValueError, KeyError) as exc:
            raise IdentityError(f"{axis}: {value!r} is not a {kind} extent") from exc
        out[axis] = _plain(value)
    return out


def _polygon(area: Mapping[str, Any], crs: str) -> Any:
    if area["crs"] != crs:
        raise IdentityError(f"area extents in {area['crs']!r} and {crs!r} cannot be combined")
    return geojson_shape(area["geometry"])


def _union(kind: str, ranges: Sequence[Any]) -> list[Any]:
    if kind == "labels":
        return sorted({label for labels in ranges for label in labels})
    if kind == "area":
        return [json.loads(text) for text in sorted({canonical_json(area) for area in ranges})]
    out: list[list[Any]] = []
    for low, high in sorted(list(pair) for pair in ranges):
        if out and low <= out[-1][1]:
            out[-1][1] = max(out[-1][1], high)
        else:
            out.append([low, high])
    return out


def _pieces(kind: str, ranges: Any) -> list[Any]:
    """Return an extent or a mark's stored ranges as pieces: labels are one flat list, not wrapped."""
    return [ranges] if kind == "labels" else list(ranges)


def _clip(kind: str, ranges: Sequence[Any], bound: Any) -> list[Any]:
    """Return the parts of `ranges` that lie inside `bound`; a shared end point is not an overlap."""
    if kind == "labels":
        return [label for label in ranges if label in bound]
    if kind == "area":
        outer = geojson_shape(bound["geometry"])
        kept = []
        for area in ranges:
            polygon = _polygon(area, bound["crs"])
            if polygon.intersects(outer) and not polygon.touches(outer):
                kept.append(area)
        return kept
    out = []
    for low, high in ranges:
        start, end = max(low, bound[0]), min(high, bound[1])
        if start < end or (start == end and (low == high or bound[0] == bound[1])):
            out.append([start, end])
    return out


def _fills(kind: str, ranges: Sequence[Any], bound: Any) -> bool:
    """Whether `ranges` cover all of `bound`."""
    if kind == "labels":
        return extent_contains(kind, ranges, bound)
    if kind == "area":
        union = unary_union([_polygon(area, bound["crs"]) for area in ranges])
        return bool(union.covers(geojson_shape(bound["geometry"])))
    return any(extent_contains(kind, pair, bound) for pair in ranges)


def _gap(kind: str, ranges: Sequence[Any], request: Any) -> Any:
    """Return the part of `request` outside `ranges`, or None when there is none."""
    if kind == "labels":
        return [label for label in request if label not in ranges] or None
    if kind == "area":
        union = unary_union([_polygon(area, request["crs"]) for area in ranges])
        rest = geojson_shape(request["geometry"]).difference(union)
        if math.isclose(rest.area, 0.0, abs_tol=1e-12):
            return None
        return {"crs": request["crs"], "geometry": _plain(geojson_mapping(rest))}
    if _fills(kind, ranges, request):
        return None
    start, end = request
    gaps = []
    for low, high in ranges:
        if low > start and start < end:
            gaps.append([start, min(low, end)])
        start = max(start, high)
    if start < end or (not gaps and request[0] == request[1]):
        gaps.append([start, end])
    return gaps or None


# Merge and derivation.


def _join(table: dict[str, Entry], entry: Entry) -> str:
    """Add `entry` to `table` by key, uniting what it produces; final marks are set by the caller."""
    key = entry.key
    known = table.get(key)
    if known is None:
        table[key] = replace(entry, final=None)
        return key
    if type(known) is not type(entry) or known.content() != entry.content():
        raise IdentityError(f"two entries with the key {key} differ in content")
    if isinstance(known, MethodStep) and isinstance(entry, MethodStep):
        table[key] = replace(known, produces=(*known.produces, *entry.produces))
    return key


def _ordered(table: Mapping[str, Entry]) -> Identity:
    """Return the identity of the final entries in `table` and every entry they were made from."""
    keep: set[str] = set()
    stack = [key for key, entry in table.items() if entry.final is not None]
    while stack:
        key = stack.pop()
        if key in keep:
            continue
        keep.add(key)
        entry = table[key]
        if isinstance(entry, MethodStep):
            for inputs in entry.inputs.values():
                for parent_key in inputs:
                    if parent_key not in table:
                        raise IdentityError(f"step {key} names the unknown input {parent_key}")
                    stack.append(parent_key)
    sources = tuple(entry for key in sorted(keep) if isinstance(entry := table[key], SourceEntry))
    made = {key: entry for key in keep if isinstance(entry := table[key], MethodStep)}

    waiting: dict[str, set[str]] = {}
    after: dict[str, list[str]] = {}
    for key, entry in made.items():
        needed = {parent_key for inputs in entry.inputs.values() for parent_key in inputs if parent_key in made}
        waiting[key] = needed
        for parent_key in needed:
            after.setdefault(parent_key, []).append(key)
    ready = [key for key, needed in waiting.items() if not needed]
    heapq.heapify(ready)
    steps = []
    while ready:
        key = heapq.heappop(ready)
        steps.append(made[key])
        for follower in after.get(key, ()):
            waiting[follower].discard(key)
            if not waiting[follower]:
                heapq.heappush(ready, follower)
    return Identity(sources=sources, steps=tuple(steps))


def _cover(axis: str, found: set[str | None], profile: Profile) -> list[Any] | None:
    """Return the union of the boxes' values on `axis`, or None when one of them is unbounded."""
    if None in found:
        return None
    kind = _kind(profile, axis)
    return _union(kind, [piece for text in found for piece in _pieces(kind, json.loads(text))])


def _same(kind: str, left: list[Any] | None, right: list[Any] | None) -> bool:
    """Whether two covers on one axis hold the same values; areas are compared as geometry."""
    if left is None or right is None or kind != "area":
        return left == right
    return all(_fills(kind, left, area) for area in right) and all(_fills(kind, right, area) for area in left)


def _merged_mark(
    key: str,
    marks: Sequence[tuple[int, Final]],
    extents: Sequence[Mapping[str, Any]],
    differing: set[str],
    profile: Profile,
) -> Final:
    """Return the mark of one entry from the marks it holds in the parents listed by index."""
    variables = _names(name for _, mark in marks for name in mark.variables)
    in_every_parent = len({index for index, _ in marks}) == len(extents)
    if in_every_parent and all(mark.variables == variables and not mark.ranges for _, mark in marks):
        return Final(variables)

    axes = sorted(differing.union(*(mark.ranges for _, mark in marks)))
    boxes: list[tuple[tuple[str, ...], dict[str, str]]] = []
    for index, mark in marks:
        box = {}
        for axis in axes:
            if axis in mark.ranges:
                box[axis] = canonical_json(mark.ranges[axis])
            elif axis in extents[index]:
                kind = _kind(profile, axis)
                value = extents[index][axis]
                box[axis] = canonical_json(value if kind == "labels" else [value])
        boxes.append((mark.variables, box))

    # One mark states one set of ranges for all its variables and each axis on its own, so
    # coverage that depends on the variable or on a combination of axes cannot be written down.
    values = {axis: {box.get(axis) for _, box in boxes} for axis in axes}
    varying = [axis for axis, found in values.items() if len(found) > 1]
    if len(varying) > 1:
        covers = {frozenset(canonical_json(box) for held, box in boxes if name in held) for name in variables}
        distinct = {canonical_json(box) for _, box in boxes}
        differs = len(covers) > 1 or len(distinct) != math.prod(len(values[axis]) for axis in varying)
    else:
        # Along a single axis only the joined coverage counts, however the parents split it.
        differs = False
        for axis in varying:
            first, *rest = [
                _cover(axis, {box.get(axis) for held, box in boxes if name in held}, profile) for name in variables
            ]
            differs = any(not _same(_kind(profile, axis), first, other) for other in rest)
    if differs:
        raise IdentityError(f"entry {key}: its coverage differs by variable or by a combination of axes")

    ranges = {axis: cover for axis, found in values.items() if (cover := _cover(axis, found, profile)) is not None}
    return Final(variables, ranges)


def _trim(extent: Mapping[str, Any], bounds: Mapping[str, Any], profile: Profile) -> dict[str, Any] | None:
    """Return a parent's `extent` limited to `bounds`, or None when the two do not overlap.

    An axis on which the parent covers all of the bound reads as the bound itself.
    """
    out = dict(extent)
    for axis in extent.keys() & bounds.keys():
        kind, bound = _kind(profile, axis), bounds[axis]
        kept = _clip(kind, extent[axis] if kind == "labels" else [extent[axis]], bound)
        if not kept:
            return None
        if _fills(kind, kept, bound):
            out[axis] = bound
        else:
            out[axis] = kept if kind == "labels" else kept[0]
    return out


def _joined(
    parents: Sequence[Parent],
    profile: Profile,
    held: set[str] | None = None,
    bounds: Mapping[str, Any] | None = None,
) -> dict[str, Entry]:
    """Return every parent entry by key, marked for the `held` variables within `bounds`.

    None for `held` takes every variable. Coverage is judged only on what is taken.
    """
    bounds = bounds or {}
    extents: list[dict[str, Any]] = []
    table: dict[str, Entry] = {}
    marks: dict[str, list[tuple[int, Final]]] = {}
    for index, parent in enumerate(parents):
        extent = _trim(_normalize_extent(parent.extent, profile), bounds, profile)
        extents.append(extent or {})
        for entry in parent.identity.entries:
            key = _join(table, entry)
            mark = entry.final
            if mark is None or extent is None:
                continue
            if held is not None:
                variables = held.intersection(mark.variables)
                if not variables:
                    continue
                mark = replace(mark, variables=tuple(variables))
            mark = _limit(mark, bounds, profile)
            if mark is not None:
                marks.setdefault(key, []).append((index, mark))
    differing = {
        axis
        for extent in extents
        for axis in extent
        if len({canonical_json(other[axis]) for other in extents if axis in other}) > 1
    }
    for key, found in marks.items():
        table[key] = replace(table[key], final=_merged_mark(key, found, extents, differing, profile))
    return table


@promotable("shared.keyed_merge")
def merge(parents: Sequence[Parent], *, profile: Profile | None = None) -> Identity:
    """Join the parents' entries by key, independently of their order and of repeats."""
    return _ordered(_joined(parents, profile or load_profile()))


def _limit(mark: Final, extent: Mapping[str, Any], profile: Profile) -> Final | None:
    """Return `mark` limited to `extent`, or None when nothing of it lies inside."""
    ranges = {}
    for axis, stored in mark.ranges.items():
        if axis not in extent:
            ranges[axis] = stored
            continue
        kind = _kind(profile, axis)
        kept = _clip(kind, stored, extent[axis])
        if not kept:
            return None
        if not _fills(kind, kept, extent[axis]):
            ranges[axis] = kept
    return Final(mark.variables, ranges)


def derive(
    parents: Sequence[Parent],
    steps: Sequence[MethodStep] = (),
    *,
    variables: Iterable[str],
    extent: Mapping[str, Any] | None = None,
    profile: Profile | None = None,
) -> Identity:
    """Return the identity of an artifact holding `variables` over `extent`, made from `parents`.

    A step that names no inputs takes the final entries of each parent role when it is the first,
    and otherwise the step before it. A variable is marked on the last step that produces it, or
    keeps the parents' final entry. Entries behind no held data are left out.
    """
    profile = profile or load_profile()
    held = set(variables)
    if not held:
        raise IdentityError("an artifact holds at least one variable")
    bounds = _normalize_extent(extent or {}, profile)
    reproduced = {name for step in steps for name in step.produces}
    table = _joined(parents, profile, held - reproduced, bounds)

    by_role: dict[str, set[str]] = {}
    for parent in parents:
        finals = {entry.key for entry in parent.identity.entries if entry.final is not None}
        by_role.setdefault(parent.role, set()).update(finals)

    produced_by: dict[str, str] = {}
    previous: str | None = None
    for step in steps:
        if not step.produces:
            raise IdentityError(f"step {step.decision}: names no variable it produces")
        if not step.inputs:
            step = replace(step, inputs=by_role if previous is None else {CHAIN_ROLE: (previous,)})
        previous = _join(table, step)
        produced_by.update(dict.fromkeys(held.intersection(step.produces), previous))

    for key, entry in table.items():
        # Ranges joined from several parents can together cover the whole artifact.
        mark = None if entry.final is None else _limit(entry.final, bounds, profile)
        new = [name for name, producer in produced_by.items() if producer == key]
        if new:
            # A newly produced variable covers the whole artifact.
            mark = Final((*new, *(mark.variables if mark else ())))
        table[key] = replace(entry, final=mark)

    marked = {name for entry in table.values() if entry.final is not None for name in entry.final.variables}
    if held - marked:
        raise IdentityError(f"no entry produced {', '.join(sorted(held - marked))} over this extent")
    return _ordered(table)


def history(
    identity: Identity,
    variable: str,
    extent: Mapping[str, Any] | None = None,
    *,
    profile: Profile | None = None,
) -> History:
    """Return the final entries covering `variable` over `extent` and what they were made from.

    When part of the request is covered by no final entry, only that part is returned.
    """
    profile = profile or load_profile()
    request = _normalize_extent(extent or {}, profile)
    marked = [
        (entry, entry.final)
        for entry in identity.entries
        if entry.final is not None and variable in entry.final.variables
    ]
    chosen = [
        (entry, mark)
        for entry, mark in marked
        if all(
            _clip(_kind(profile, axis), mark.ranges[axis], bound)
            for axis, bound in request.items()
            if axis in mark.ranges
        )
    ]
    if not chosen:
        return History(uncovered=request)
    uncovered = {}
    for axis, bound in request.items():
        if all(axis in mark.ranges for _, mark in chosen):
            kind = _kind(profile, axis)
            pieces = [piece for _, mark in chosen for piece in _pieces(kind, mark.ranges[axis])]
            gap = _gap(kind, _union(kind, pieces), bound)
            if gap is not None:
                uncovered[axis] = gap
    if uncovered:
        return History(uncovered=uncovered)

    wanted = {entry.key for entry, _ in chosen}
    for step in reversed(identity.steps):
        if step.key in wanted:
            wanted.update(key for inputs in step.inputs.values() for key in inputs)
    return History(
        sources=tuple(entry for entry in identity.sources if entry.key in wanted),
        steps=tuple(entry for entry in identity.steps if entry.key in wanted),
    )


def reconstruct_identity(path: str | Path, *, profile: Profile | None = None) -> Identity:
    """Return the identity stored in the artifact at `path`, reading nothing else.

    A result has no identity and is refused for the same reason a result is refused as an input.
    """
    with open_artifact(path, profile=profile) as data:
        if RESULT_MARK in data.variables:
            raise IdentityError(f"{path}: it is a result, which has no identity")
        try:
            source_list, step_list = (data[FIELD_PREFIX + name].values.item() for name in (SOURCE_LIST, STEP_LIST))
        except KeyError as exc:
            raise IdentityError(f"{path}: holds no identity ({exc.args[0]})") from exc
    return Identity.from_fields(source_list, step_list)
