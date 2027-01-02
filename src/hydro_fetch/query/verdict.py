"""Whether a store can supply an entry of a saved request, judged from records alone.

`judge` reads the sidecars of the finished products below a root and compares each with the
request by the rules `declare_relation` states. No values are opened and no index is saved. A
raw store holds source files and no products; `judge_raw` compares the content of their records,
handed in as plain data, with the files the request needs.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pandas
import pyproj
import shapely
from shapely.geometry import mapping, shape
from shapely.ops import transform

from hydro_fetch import __version__
from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import (
    DEPENDENCE,
    DEPENDENCE_ARMS,
    Registry,
    current_value_versions,
    load_registry,
)
from hydro_fetch.product.profile import RELATIONS, extent_contains, load_profile
from hydro_fetch.product.record import (
    PROFILE_URI,
    ROOT_ID,
    SIDECAR_SUFFIX,
    RecordError,
    day_checksums,
    day_of,
    day_runs,
    files_checksum,
    volatile_place,
)
from hydro_fetch.product.relation import RelationDeclaration, declare_relation, stored_files
from hydro_fetch.product.schema import NOT_APPLICABLE
from hydro_fetch.query.extent import widen
from hydro_fetch.query.region import carry
from hydro_fetch.query.request import Request, _periods, _run, _whole, _widened

__all__ = ["Candidate", "Row", "Verdict", "find_product", "input_need", "judge", "judge_raw"]

_EXACT, _CONTAINS, _NOT_COMPARED = RELATIONS
_DEGREES = "EPSG:4326"
_NO_KIND = "none"
# The fields that differ between the artifacts of one product, so they do not tell candidates apart.
_PER_ARTIFACT = ("requested_span", "retrieved_span", "source_files", "lost_days")

_ADVICE = {
    "conforms_to": "make the product again",
    "source_list": "change the request",
    "step_list": "change the request",
    "requested_span": "extend the store",
    "retrieved_span": "extend the store",
    "chain_complete": "make the product again",
    "value_versions": "make the product again",
    "source_files": "make the product again",
    "lost_days": "change the list of the project or make the product again",
    "product_class": "change the request",
    "units": "change the request",
    "quantity_kind": "change the request",
    "timestep": "change the request",
    "timezone": "change the request",
    "crs": "change the request",
    "datum": "change the request",
    "time_stamp_position": "change the request",
    "feature_id": "change the request",
    "feature_authority": "change the request",
}

_FileKey = tuple[str, str, tuple[str, ...], str]  # dataset, name, runs of days, area
_Held = Mapping[_FileKey, set[str | None]]  # the marks a store holds for each file
_DayKey = tuple[str, tuple[str, ...], str]  # dataset, runs of days, area


@dataclass(frozen=True)
class Row:
    """One field of the profile: what is asked, what is stored and whether they match.

    `matches` is None for a field that is only shown.
    """

    field: str
    requested: Any
    stored: Any
    matches: bool | None
    advice: str | None = None


@dataclass(frozen=True)
class Candidate:
    """Artifacts with equal compared facts: the days they hold, and the table of one over the whole span."""

    path: str
    table: tuple[Row, ...]
    held: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class Verdict:
    """What a store can supply of one entry. Days are ISO texts and `held` maps each to its files."""

    label: str
    table: tuple[Row, ...]
    held: Mapping[str, tuple[str, ...]]
    missing: tuple[str, ...]
    not_published: tuple[str, ...]
    accepted_as_lost: tuple[str, ...]
    reasons: Mapping[str, str]
    pieces: tuple[tuple[str, ...], ...]
    others: tuple[Candidate, ...] = ()


# ---------------------------------------------------------------- what is asked of the entry


def input_need(request: Request, label: str) -> dict[str, Any] | None:
    """Return the region and the days the entries of `request` read of `label`, or None.

    It is the `need` of `judge` for an entry read by another: margins included, also those of the
    readers of its readers, and over all readers the union of their regions and the span of their
    days.
    """
    entries = request.document["products"]["entries"]
    days: list[date] = []
    areas: list[Mapping[str, Any]] = []
    for name, entry in entries.items():
        records = [record for record in entry["inputs"] if record.get("label") == label]
        if not records:
            continue
        # What this reader is itself asked for by its own readers widens what it reads.
        asked = input_need(request, name)
        first, last = (date.fromisoformat(text) for text in entry["days"]["covered"])
        if asked is not None:
            low, high = (date.fromisoformat(text) for text in asked["days"])
            first = min(first, _whole(low, low, entry["timestep"])[0])
            last = max(last, _whole(high, high, entry["timestep"])[1])
        for record in records:
            days.extend(_widened(record["margins"], first, last))
            areas.append(record.get("region", entry["region"]))
            if asked is not None and entry["extent"] != "full_domain":
                areas.append(_read_over(asked["region"], entries[label]["grid"], record["cells"]))
    if not areas:
        return None
    crs = areas[0]["crs"]
    if any(area["crs"] != crs for area in areas):
        raise ProcessingError(f"products.{label}: its readers ask regions in several coordinate systems")
    region = areas[0]
    if len(areas) > 1:
        union = shapely.union_all([shape(area["geometry"]) for area in areas])
        region = {"crs": crs, "geometry": json.loads(json.dumps(mapping(union)))}
    return {"region": dict(region), "days": [min(days).isoformat(), max(days).isoformat()]}


def _read_over(area: Mapping[str, Any], grid: Mapping[str, Any] | None, cells: int) -> Mapping[str, Any]:
    """Return the region an input is read over when its reader is asked for `area`."""
    if grid is None:
        return area
    target = Grid(grid["crs"], tuple(grid["x"]), tuple(grid["y"]), grid["nx"], grid["ny"])
    geometry = shape(area["geometry"])
    if area["crs"] != target.crs:
        geometry = carry(geometry, area["crs"], target)
    return {"crs": target.crs, "geometry": mapping(widen(geometry, target, cells))}


@cache
def _to_degrees(crs: str) -> pyproj.Transformer:
    return pyproj.Transformer.from_crs(crs, _DEGREES, always_xy=True)


def _degrees(area: Mapping[str, Any]) -> Any:
    geometry = shape(area["geometry"])
    if pyproj.CRS.from_user_input(area["crs"]).is_geographic:
        return geometry
    # More corners, so that an edge that bends in degrees is followed.
    min_x, min_y, max_x, max_y = geometry.bounds
    step = max(max_x - min_x, max_y - min_y) / 100
    if step > 0:
        geometry = shapely.segmentize(geometry, step)
    return transform(_to_degrees(area["crs"]).transform, geometry)


@cache
def _area_shape(text: str) -> Any:
    """Return the area of a source file as a shape in degrees, or None when it cannot be read."""
    for read in (shapely.from_wkt, lambda value: shape(json.loads(value))):
        try:
            found = read(text)
        except (shapely.errors.GEOSException, ValueError, TypeError, KeyError, AttributeError):
            continue
        if found is not None and not found.is_empty:
            return found
    return None


@dataclass(frozen=True)
class _Window:
    """One request of a single entry: its days, and the listed days and source files behind them."""

    asked: tuple[date, date]
    covered: tuple[date, date]
    needed: Mapping[str, frozenset[date]]  # by dataset, margins and closing days apart
    files: Mapping[_FileKey, str | None]  # the needed files of the listings with their marks
    gone: Any  # tells whether a stored file the listings no longer name is needed
    gone_day: Any  # tells the same of stored days for which the listings name no file
    lost: frozenset[tuple[str, str]]


class _Asked:
    """What a request asks of one entry, and the listings behind it."""

    def __init__(
        self,
        request: Request,
        label: str,
        need: Mapping[str, Any] | None,
        declaration: RelationDeclaration,
    ) -> None:
        self.request = request
        self.label = label
        self.declaration = declaration
        document = request.document
        entry = document["products"]["entries"][label]
        work = request._days()
        self.lost = work.lost
        if need is not None:
            first, last = (date.fromisoformat(text) for text in need["days"])
            entry = {**entry, "days": work.entry(label, first, last), "region": dict(need["region"])}
        self.entry = entry
        self.entries = document["products"]["entries"]
        self.extra_region = None if need is None else need["region"]
        self.asked = tuple(date.fromisoformat(text) for text in entry["days"]["asked"])
        published = set(entry["days"]["published"])
        first, last = (date.fromisoformat(text) for text in entry["days"]["covered"])
        self.periods = [
            period for period in _periods(first, last, entry["timestep"]) if period[0].isoformat() in published
        ]
        self.names: dict[str, set[str]] = {}
        self.listed: dict[tuple[str, str | None], list[tuple[str, tuple[date, ...], str, str | None]]] = {}
        for (dataset, station), listing in work.listings.items():
            for file in listing.files:
                self.names.setdefault(dataset, set()).add(file.name)
                if file.days:
                    self.listed.setdefault((dataset, station), []).append(
                        (file.name, tuple(sorted(file.days)), file.area, file.mark)
                    )
        self.listed_days: set[_DayKey] = {
            (dataset, day_runs(days), area) for (dataset, _), files in self.listed.items() for _, days, area, _ in files
        }
        self.regions: dict[str, Any] = {}

    def _reads(
        self, label: str, first: date, last: date
    ) -> Iterable[tuple[tuple[str, str | None, str | None], date, date, Any]]:
        """Yield what `label` needs when the judged entry makes first to last.

        Each item is a dataset, station and closing rule with the days read and their region. The
        stations are those the entry behind `label` names and those of the judged entry.
        """
        entry = self.entries[label]
        outer = [item["id"] for item in self.entry["stations"]]
        for record in entry["inputs"]:
            if "label" in record:
                yield from self._reads(record["label"], *_widened(record["margins"], first, last))
                continue
            own = [] if record["station"] is None else [record["station"]]
            for station in dict.fromkeys([*own, *outer]) or [None]:
                yield (
                    (record["dataset"], station, record["closing_file"]),
                    *_widened(record["margins"], first, last),
                    record.get("region", entry["region"]),
                )

    def _ground(self, dataset: str, areas: Iterable[Mapping[str, Any]]) -> Any:
        if dataset not in self.regions:
            found = [_degrees(area) for area in areas]
            if self.extra_region is not None:
                found.append(_degrees(self.extra_region))
            self.regions[dataset] = shapely.union_all(found)
        return self.regions[dataset]

    def window(self, periods: Sequence[tuple[date, date]]) -> _Window:
        """Return the request for the published `periods` alone."""
        covered = (periods[0][0], periods[-1][1])
        asked = (max(self.asked[0], covered[0]), min(self.asked[1], covered[1]))
        groups: dict[tuple[str, str | None, str | None], set[date]] = {}
        needed: dict[str, set[date]] = {}
        areas: dict[str, list[Mapping[str, Any]]] = {}
        for first, last in periods:
            for group, low, high, area in self._reads(self.label, first, last):
                days = _run(low, high)
                groups.setdefault(group, set()).update(days)
                needed.setdefault(group[0], set()).update(days)
                areas.setdefault(group[0], []).append(area)

        def needs(group: tuple[str, str | None, str | None], days: Iterable[date], area: str) -> bool:
            # The declaration states which day besides its own the file of a day holds a period of.
            dataset, _, rule = group
            position = "instantaneous" if rule is None else ("interval_end" if rule == "next_day" else "interval_start")
            offset = self.declaration.lost_day_files[position]
            wanted = groups[group] - self.lost.get(dataset, set())
            if not any(
                day in wanted or (offset is not None and day + timedelta(days=offset) in wanted) for day in days
            ):
                return False
            found = _area_shape(area)
            if found is None:
                return True
            ground = self._ground(dataset, areas[dataset])
            return bool(found.intersects(ground) and not found.touches(ground))

        files: dict[_FileKey, str | None] = {}
        for group in groups:
            dataset, station, _ = group
            for name, days, area, mark in self.listed.get((dataset, station), ()):
                if needs(group, days, area):
                    files[dataset, name, day_runs(days), area] = mark

        def needed_by_any(dataset: str, runs: Sequence[str], area: str) -> bool:
            days = [
                day
                for first, last in zip(runs[::2], runs[1::2], strict=True)
                for day in _run(date.fromisoformat(first), date.fromisoformat(last))
            ]
            return any(needs(group, days, area) for group in groups if group[0] == dataset)

        def gone(key: _FileKey) -> bool:
            dataset, name, runs, area = key
            return name not in self.names.get(dataset, ()) and needed_by_any(dataset, runs, area)

        def gone_day(key: _DayKey) -> bool:
            return key not in self.listed_days and needed_by_any(*key)

        return _Window(
            asked=asked,
            covered=covered,
            needed={dataset: frozenset(days) for dataset, days in needed.items()},
            files=files,
            gone=gone,
            gone_day=gone_day,
            lost=frozenset(
                (dataset, day.isoformat())
                for dataset, days in needed.items()
                for day in days & self.lost.get(dataset, set())
            ),
        )


def _stored_days(bounds: Sequence[Any], position: str | None, timestep: str) -> tuple[date, date]:
    """Return the first and last day that a stored span states.

    The stamps are those `Request.requested_extent` writes: the first and last step of the span,
    at their start or, for `position` at the end of the interval, at their end. A step of months
    or years, which is never stamped at its end, holds its whole period when it begins on the
    first day of it; a single stamp on another day states that day alone.
    """
    low, high = (pandas.to_datetime(value, utc=True) for value in bounds)
    if timestep not in ("P1M", "P1Y"):
        before = pandas.Timedelta(microseconds=1 if position == "interval_end" else 0)
        return (low - before).date(), (high - before).date()
    if low == high:
        day = low.date()
        boundary = day.day == 1 and (timestep == "P1M" or day.month == 1)
        return _whole(day, day, timestep) if boundary else (day, day)
    step = pandas.DateOffset(months=1) if timestep == "P1M" else pandas.DateOffset(years=1)
    return low.date(), (high + step - pandas.Timedelta(microseconds=1)).date()


def _files_hold(files: Mapping[_FileKey, str | None], held: _Held) -> bool:
    """Whether every needed file is held with its current mark alone. A file without a mark is none."""
    return all(mark is not None and held.get(key) == {mark} for key, mark in files.items())


def _by_day(files: Mapping[_FileKey, str | None]) -> dict[_DayKey, list[tuple[str, str | None]]]:
    """Return the name and mark of `files` by the dataset, days and area they share."""
    found: dict[_DayKey, list[tuple[str, str | None]]] = {}
    for (dataset, name, days, area), mark in files.items():
        found.setdefault((dataset, days, area), []).append((name, mark))
    return found


# ---------------------------------------------------------------- the stored artifacts


@dataclass(frozen=True)
class _Artifact:
    path: str
    fields: Mapping[str, Any]
    volatile: Mapping[str, Any]
    held: _Held  # of a product that names its source files
    checksums: Mapping[_DayKey, set[str]] | None  # of a product that states them by day


def _record(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the record fields of the product at `path` and its volatile facts, from its sidecar."""
    profile = load_profile()
    try:
        document = json.loads(path.with_name(path.name + SIDECAR_SUFFIX).read_text(encoding="utf-8"))
        entities = {entity["@id"]: entity for entity in document["@graph"]}
        root = entities[ROOT_ID]
        fields = {name: json.loads(root[name]) for name in profile.fields if name in root}
        volatile = {}
        for name, declared in profile.fields.items():
            if declared.determinism == "volatile":
                entity, term = volatile_place(name)
                volatile[name] = entities.get(entity, {}).get(term)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ProcessingError(f"{path}: its record cannot be read: {exc}") from exc
    return fields, volatile


def _artifact(path: Path) -> _Artifact:
    fields, volatile = _record(path)
    held: dict[_FileKey, set[str | None]] = {}
    checksums = None
    try:
        groups = fields.get("source_files", ())
        if any("checksums" in group for group in groups):
            checksums = day_checksums(groups)
        else:
            for group in groups:
                for file in group["files"]:
                    key = (group["dataset"], file["name"], tuple(group["days"]), group["area"])
                    held.setdefault(key, set()).add(file["mark"])
    except (TypeError, KeyError, RecordError) as exc:
        raise ProcessingError(f"{path}: its record holds unreadable source files: {exc}") from exc
    return _Artifact(str(path), fields, volatile, held, checksums)


def _products(root: str | Path) -> list[_Artifact]:
    """Return every finished product below `root`, in path order."""
    found: list[_Artifact] = []
    for folder, names, _ in os.walk(root):
        products = stored_files(folder)
        found.extend(_artifact(path) for path in products)
        # A product that is a directory holds no other product.
        inside = {path.name for path in products}
        names[:] = [name for name in names if not name.startswith(".") and name not in inside]
    return sorted(found, key=lambda item: item.path)


def find_product(root: str | Path, product: str | Path) -> list[Path] | None:
    """Return the files of the product in the folder `product` below `root`, or None when it is absent."""
    relative = Path(product)
    if relative.is_absolute() or ".." in relative.parts:
        raise ConfigurationError(
            [Problem("product", "a product is named by its folder below the root of its store", str(product))]
        )
    files = stored_files(Path(root) / relative)
    identities = set()
    for path in files:
        fields, _ = _record(path)
        try:
            identities.add(
                (
                    tuple(sorted(entry["key"] for entry in fields["source_list"])),
                    tuple(sorted(entry["key"] for entry in fields["step_list"])),
                    fields["product_class"],
                )
            )
        except (TypeError, KeyError) as exc:
            raise ProcessingError(f"{path}: its record does not describe a product: {exc}") from exc
    if len(identities) > 1:
        raise ConfigurationError([Problem("product", "the folder holds several products", str(product))])
    return files or None


# ---------------------------------------------------------------- the comparison


def _values(stored: Any, variables: Sequence[str] | None) -> list[Any]:
    """Return the values of a fact stated once or per variable, for `variables`."""
    if not isinstance(stored, Mapping):
        return [stored]
    return [value for name, value in stored.items() if variables is None or name in variables]


def _kinded(fields: Mapping[str, Any]) -> list[str] | None:
    """Return the variables that have a kind, or None when the kind is stated once for all."""
    kinds = fields.get("quantity_kind")
    if not isinstance(kinds, Mapping):
        return None
    return [name for name, kind in kinds.items() if kind != _NO_KIND]


def _set_holds(relation: str, stored: set[Any], wanted: set[Any]) -> bool:
    return wanted <= stored if relation == _CONTAINS else stored == wanted


class _Comparison:
    """Compares artifacts with windows of one entry, field by field."""

    def __init__(self, asked: _Asked, registry: Registry) -> None:
        self.asked = asked
        self.declaration = declaration = asked.declaration
        self.profile = load_profile()
        entry = asked.entry
        self.steps = self.compared_steps(entry["steps"])
        self.value_versions = current_value_versions(
            [MethodStep(**{k: v for k, v in step.items() if k != "key"}) for step in entry["steps"]],
            registry=registry,
        )
        instant = entry["kind"]["time"] == "instant"
        self.positions = ("instantaneous",) if instant else ("interval_end", "interval_start")
        self.dependent_axes = {
            axis
            for arm, value in declaration.window_dependence.items()
            if value != DEPENDENCE[0]
            for axis in declaration.arm_axes[arm]
        }
        self.days_dependent = declaration.window_dependence[DEPENDENCE_ARMS[0]] != DEPENDENCE[0]
        features = entry.get("features")
        if features is not None:
            content = asked.request.document["contents"][features["digest"]]
            self.features = {item["name"] for item in content}
            self.authority = {features["named_by"]}
        else:
            stations = entry["stations"]
            self.features = {item["id"] for item in stations} or None
            self.authority = {item["agency"] for item in stations} or None

    def compared_steps(self, steps: Sequence[Mapping[str, Any]]) -> set[str]:
        """Return the keys of `steps` with the settings left out that are not compared."""
        by_key = {step["key"]: step for step in steps}
        done: dict[str, str] = {}

        def rekey(key: str) -> str:
            if key not in by_key:
                return key
            if key not in done:
                step = by_key[key]
                decision, option = step["decision"], step["option"]
                settings = {
                    name: value
                    for name, value in step["settings"].items()
                    if self.declaration.settings.get((decision, option, name)) != _NOT_COMPARED
                }
                inputs = {role: tuple(rekey(item) for item in keys) for role, keys in step["inputs"].items()}
                done[key] = MethodStep(decision, option, settings, inputs).key
            return done[key]

        return {rekey(key) for key in by_key}

    def rows(self, artifact: _Artifact, window: _Window) -> tuple[Row, ...]:
        return tuple(self._row(name, artifact, window) for name in self.profile.fields)

    def _row(self, name: str, artifact: _Artifact, window: _Window) -> Row:
        if self.profile.fields[name].determinism == "volatile":
            return Row(name, None, artifact.volatile.get(name), None)
        stored = artifact.fields.get(name)
        relation = self.declaration.fields[name]
        if name == "product_class":
            wanted = self.asked.entry["class"]
            matches = stored == wanted or (stored, wanted) in self.declaration.class_exceptions
        elif relation == _NOT_COMPARED:
            wanted = {"code_identity": __version__, "config_identity": self.asked.request.products_digest}.get(name)
            return Row(name, wanted, stored, None)
        else:
            wanted, matches = self._compare(name, relation, stored, artifact, window)
        advice = None if matches is not False else _ADVICE[name]
        return Row(name, wanted, stored, matches, advice)

    def _compare(
        self, name: str, relation: str, stored: Any, artifact: _Artifact, window: _Window
    ) -> tuple[Any, bool | None]:
        """Return the requested value of one field and whether the stored one holds it."""
        entry = self.asked.entry
        fields = artifact.fields
        if name in ("feature_id", "feature_authority"):
            wanted = self.features if name == "feature_id" else self.authority
            if wanted is None:
                return None, None
            found = set() if stored is None else {*(stored if isinstance(stored, list) else _values(stored, None))}
            return sorted(wanted), _set_holds(relation, found, wanted)
        if name == "source_files":
            if artifact.checksums is None:
                wanted_files = sorted((dataset, file, mark) for (dataset, file, _, _), mark in window.files.items())
            else:
                wanted_files = sorted(
                    (dataset, days, area, files_checksum(pairs))
                    for (dataset, days, area), pairs in _by_day(window.files).items()
                )
            return wanted_files, self._files(relation, artifact, window)
        if name == "datum":
            wanted = NOT_APPLICABLE if entry["datum"] is None else entry["datum"]
            found = _values(NOT_APPLICABLE if stored is None else stored, _kinded(fields))
            return wanted, all(value == wanted for value in found)
        if stored is None:
            return self._plain_wanted(name), False
        if name == "conforms_to":
            wanted = self._plain_wanted(name)
            return wanted, stored == wanted
        if name == "source_list":
            wanted = {source["key"] for source in entry["sources"]}
            return sorted(wanted), _set_holds(relation, {item["key"] for item in stored}, wanted)
        if name == "step_list":
            return sorted(self.steps), _set_holds(relation, self.compared_steps(stored), self.steps)
        if name in ("requested_span", "retrieved_span"):
            return self._span(name, relation, stored, fields, window)
        if name == "value_versions":
            return self.value_versions, self._versions(stored)
        if name == "lost_days":
            return self._lost(relation, stored, window)
        if name == "chain_complete":
            return True, stored is True
        wanted = self._plain_wanted(name)
        found = _values(stored, _kinded(fields))
        if name == "quantity_kind":
            found = [value for value in found if value != _NO_KIND]
        if name == "time_stamp_position":
            return wanted, bool(found) and all(value in wanted for value in found)
        return wanted, bool(found) and all(value == wanted for value in found)

    def _plain_wanted(self, name: str) -> Any:
        entry = self.asked.entry
        if name == "conforms_to":
            return f"{PROFILE_URI}/{self.profile.version}"
        if name == "units":
            return entry["unit"]
        if name == "quantity_kind":
            return entry["kind"]["kind"]
        if name == "timestep":
            return entry["timestep"]
        if name == "timezone":
            return "UTC"
        if name == "crs":
            return (entry["grid"] or entry["region"])["crs"]
        if name == "time_stamp_position":
            return self.positions
        return None

    def _span(
        self, name: str, relation: str, stored: Any, fields: Mapping[str, Any], window: _Window
    ) -> tuple[Any, bool]:
        """Compare a stored span, in days and region, with the days asked for or covered."""
        retrieved = name == "retrieved_span"
        days = window.covered if retrieved else window.asked
        region = self.asked.entry["region"]
        wanted = {"valid_time": [day.isoformat() for day in days], "horizontal": region}
        if not isinstance(stored, Mapping):
            return wanted, False
        stamps = _values(fields.get("time_stamp_position"), _kinded(fields))
        position = stamps[0] if stamps else None
        for axis, value in (("valid_time", days), ("horizontal", region)):
            if axis not in stored:
                return wanted, False
            rule = self.declaration.axis_roles[axis]
            exact = _EXACT in (relation, rule.relation) or (retrieved and axis in self.dependent_axes)
            try:
                held = stored[axis]
                if rule.extent_kind == "interval":
                    held = _stored_days(held, position, self.asked.entry["timestep"])
                if not extent_contains(rule.extent_kind, held, value):
                    return wanted, False
                if exact and not extent_contains(rule.extent_kind, value, held):
                    return wanted, False
            except (TypeError, ValueError, KeyError) as exc:
                raise ProcessingError(f"a stored extent on {axis} cannot be read: {exc}") from exc
        return wanted, True

    def _versions(self, stored: Any) -> bool:
        wanted = self.value_versions
        try:
            held = {(item["decision"], item["option"]): item["labels"] for item in stored["options"]}
            shared = stored["shared"]["labels"]
        except (TypeError, KeyError):
            return False
        asked = {(item["decision"], item["option"]): item["labels"] for item in wanted["options"]}
        if "value_versions" in self.declaration.scopes:
            held = {key: labels for key, labels in held.items() if key in asked}
        return (
            held == asked
            and shared == wanted["shared"]["labels"]
            and all(len(labels) == 1 and labels[0] is not None for labels in (*asked.values(), shared))
        )

    def _lost(self, relation: str, stored: Any, window: _Window) -> tuple[Any, bool]:
        wanted = set(window.lost)
        held = {(item["dataset"], item["day"]) for item in stored}
        if "lost_days" in self.declaration.scopes:
            held = {
                (dataset, day) for dataset, day in held if date.fromisoformat(day) in window.needed.get(dataset, ())
            }
        return sorted(wanted), _set_holds(relation, held, wanted)

    def _files(self, relation: str, artifact: _Artifact, window: _Window) -> bool:
        # Values that depend on the days processed allow no file beside the needed ones.
        exact = relation == _EXACT or self.days_dependent
        if artifact.checksums is None:
            if not _files_hold(window.files, artifact.held):
                return False
            if any(window.gone(key) for key in artifact.held):
                return False
            return not exact or set(artifact.held) == set(window.files)
        needed = _by_day(window.files)
        for key, pairs in needed.items():
            # All files that share dataset, days and area are needed together (a file without a mark is none).
            if any(mark is None for _, mark in pairs) or artifact.checksums.get(key) != {files_checksum(pairs)}:
                return False
        if any(window.gone_day(key) for key in artifact.checksums):
            return False
        return not exact or set(artifact.checksums) == set(needed)


# ---------------------------------------------------------------- the verdict


def _failing(table: Sequence[Row]) -> list[str]:
    return [row.field for row in table if row.matches is False]


def _matched(table: Sequence[Row]) -> int:
    return sum(row.matches is True for row in table)


def _days_of(periods: Iterable[tuple[date, date]]) -> list[str]:
    return [day.isoformat() for first, last in periods for day in _run(first, last)]


def _verdict(
    asked: _Asked,
    held: Mapping[str, tuple[str, ...]],
    why: Mapping[tuple[date, date], str],
    table: tuple[Row, ...] = (),
    others: tuple[Candidate, ...] = (),
    whole_window: bool = False,
) -> Verdict:
    """Sort the days of the entry and group the missing ones into pieces of work."""
    days = asked.entry["days"]
    missing_periods = [period for period in asked.periods if period[0].isoformat() not in held]
    missing = _days_of(missing_periods)
    reasons = {day.isoformat(): why[period] for period in missing_periods for day in _run(*period)}
    reasons |= dict.fromkeys(days["not_published"], "not published")
    reasons |= dict.fromkeys(days["accepted_as_lost"], "accepted as lost")
    if not missing:
        pieces: list[list[str]] = []
    elif whole_window:
        pieces = [missing]
    elif asked.entry["timestep"] in ("P1M", "P1Y"):
        pieces = [_days_of([period]) for period in missing_periods]
    else:
        pieces = [[missing[0]]]
        for day in missing[1:]:
            if date.fromisoformat(day) - date.fromisoformat(pieces[-1][-1]) == timedelta(days=1):
                pieces[-1].append(day)
            else:
                pieces.append([day])
    return Verdict(
        label=asked.label,
        table=table,
        held=held,
        missing=tuple(missing),
        not_published=tuple(days["not_published"]),
        accepted_as_lost=tuple(days["accepted_as_lost"]),
        reasons=reasons,
        pieces=tuple(tuple(piece) for piece in pieces),
        others=others,
    )


def judge(
    request: Request,
    label: str,
    root: str | Path,
    *,
    need: Mapping[str, Any] | None = None,
    registry: Registry | None = None,
) -> Verdict:
    """Say what the store below `root` can supply of the entry `label`.

    `need` is what another entry reads of this one, from `input_need`; without it the entry is
    judged as its own product.
    """
    registry = registry or load_registry()
    steps = [
        MethodStep(**{k: v for k, v in step.items() if k != "key"})
        for step in request.document["products"]["entries"][label]["steps"]
    ]
    asked = _Asked(request, label, need, declare_relation(steps, registry=registry))
    compare = _Comparison(asked, registry)
    artifacts = _products(root)
    if not asked.periods:
        return _verdict(asked, {}, {})
    if not artifacts:
        empty = dict.fromkeys(asked.periods, "the store holds no finished product")
        return _verdict(asked, {}, empty, whole_window=compare.days_dependent)

    candidates: dict[str, list[_Artifact]] = {}
    for artifact in artifacts:
        facts = {
            name: value
            for name, value in artifact.fields.items()
            if name not in _PER_ARTIFACT and asked.declaration.fields[name] != _NOT_COMPARED
        }
        facts["product_class"] = artifact.fields.get("product_class")
        if "source_list" in facts:
            facts["source_list"] = sorted(item["key"] for item in facts["source_list"])
        if "step_list" in facts:
            facts["step_list"] = sorted(compare.compared_steps(facts["step_list"]))
        candidates.setdefault(json.dumps(facts, sort_keys=True), []).append(artifact)

    # The whole span against each artifact; only when none holds it, each period on its own.
    whole = asked.window(asked.periods)
    tables = {artifact.path: compare.rows(artifact, whole) for artifact in artifacts}
    holds = {path: list(asked.periods) for path, table in tables.items() if not _failing(table)}
    windows: dict[tuple[date, date], _Window] = {}
    if not holds and not compare.days_dependent:
        windows = {period: asked.window([period]) for period in asked.periods}
        for period, window in windows.items():
            for artifact in artifacts:
                if not _failing(compare.rows(artifact, window)):
                    holds.setdefault(artifact.path, []).append(period)
    held: dict[str, tuple[str, ...]] = {}
    for artifact in artifacts:
        for day in _days_of(holds.get(artifact.path, ())):
            held.setdefault(day, (artifact.path,))

    ranked: list[tuple[tuple[int, int, str], Candidate, list[_Artifact]]] = []
    for members in candidates.values():
        own: dict[str, tuple[str, ...]] = {}
        shown: list[tuple[int, str, tuple[Row, ...]]] = []
        for artifact in members:
            periods = holds.get(artifact.path)
            table = tables[artifact.path]
            for day in _days_of(periods or ()):
                own.setdefault(day, (artifact.path,))
            shown.append((-_matched(table), artifact.path, table))
        _, path, table = min(shown, key=lambda item: item[:2])
        ranked.append(((-len(own), -_matched(table), path), Candidate(path, table, own), members))
    ranked.sort(key=lambda item: item[0])
    _, best, members = ranked[0]

    why: dict[tuple[date, date], str] = {}
    for period in asked.periods:
        if period[0].isoformat() in held:
            continue
        window = whole if compare.days_dependent else windows.get(period) or asked.window([period])
        fields = min((_failing(compare.rows(artifact, window)) for artifact in members), key=len)
        why[period] = f"the stored product differs in {', '.join(fields)}"
    return _verdict(
        asked,
        held,
        why,
        table=best.table,
        others=tuple(item[1] for item in ranked[1:]),
        whole_window=compare.days_dependent,
    )


def _held_by_records(records: Iterable[Mapping[str, Any]]) -> dict[_FileKey, set[str | None]]:
    """Return the files the records of a raw store describe, the newest entry of each name winning."""
    newest: dict[tuple[str, str], tuple[_FileKey, str | None] | None] = {}
    try:
        for record in records:
            dataset = record["archive"]
            if record.get("kind") == "withdrawal":
                newest[dataset, record["name"]] = None
                continue
            kept = record["kept"]
            for file in record["files"]:
                if not kept:
                    # Its bytes stayed with the run that retrieved them, not in the store.
                    newest[dataset, file["name"]] = None
                    continue
                days = day_runs(day_of(day) for day in file["days"])
                key = (dataset, file["name"], days, file["area"])
                newest[dataset, file["name"]] = (key, file["mark"])
    except (TypeError, KeyError, IndexError, AttributeError, RecordError) as exc:
        raise ProcessingError(f"a retrieval record handed in cannot be read: {exc!r}") from exc
    return {item[0]: {item[1]} for item in newest.values() if item is not None}


def judge_raw(
    request: Request,
    label: str,
    records: Iterable[Mapping[str, Any]] | None,
    kept: bool,
    *,
    need: Mapping[str, Any] | None = None,
    registry: Registry | None = None,
) -> Verdict:
    """Say which days of the entry `label` a raw store has all needed source files for.

    `records` is the content of the store's records in the order they were written, or None for a
    caller that has none, and `kept` says whether raw files are kept. When they are not, the
    store holds nothing, whatever the records say.
    """
    asked = _Asked(request, label, need, declare_relation(registry=registry or load_registry()))
    held: dict[str, tuple[str, ...]] = {}
    if not kept:
        return _verdict(asked, held, dict.fromkeys(asked.periods, "raw files are not kept"))
    if records is None:
        reason = "a raw store holds no finished product; judge_raw with its records tells which source files are there"
        return _verdict(asked, held, dict.fromkeys(asked.periods, reason))
    stored = _held_by_records(records)
    why: dict[tuple[date, date], str] = {}
    for period in asked.periods:
        files = asked.window([period]).files
        if files and _files_hold(files, stored):
            for day in _days_of([period]):
                held[day] = tuple(sorted(name for _, name, _, _ in files))
        else:
            why[period] = "a needed source file is not held with its current mark"
    return _verdict(asked, held, why)
