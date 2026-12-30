"""Made-up stores for the tests of the relation declaration and of query.

A store holds a product's identity and the facts its record states: its class, its value
versions, its source files and the days it lists as lost. The reader `serves` takes the relation
of every field, the scope of each compared field and the rule for the file of a listed day from
the declaration alone, so a test can drop one of them and see the verdict change.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.emit import span_days
from hydro_fetch.product.identity import Identity, MethodStep, Parent, SourceEntry, derive
from hydro_fetch.product.options import current_value_versions
from hydro_fetch.product.record import Retrieval, day_of, source_files
from hydro_fetch.product.relation import RelationDeclaration, StoreRecord

AREA = "crs=EPSG:4326; x=0..1; y=0..1"
DATASET = "gauges"
STAMP = "2026-02-02T00:00:00Z"
JULY = ("2026-07-01", "2026-07-31")
MARK = "current"


def _days(first: date, last: date) -> list[date]:
    out: list[date] = []
    day = first
    while day <= last:
        out.append(day)
        day += timedelta(days=1)
    return out


def _stamp(day: date, position: str, *, opening: bool) -> str:
    if position == "interval_end":
        if opening:
            return f"{day.isoformat()}T00:00:02Z"
        return f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z"
    return f"{day.isoformat()}T00:00:00Z" if opening else f"{day.isoformat()}T23:59:59Z"


@dataclass(frozen=True)
class StoredProduct:
    """A made-up stored product: its class, its identity and the facts its record holds."""

    product_class: str
    variables: tuple[str, ...]
    extent: dict[str, Any]
    identity: Identity
    position: str
    value_versions: dict[str, Any]
    source_files: tuple[dict[str, Any], ...]
    lost_days: tuple[tuple[str, str], ...]

    @property
    def record(self) -> StoreRecord:
        return StoreRecord("store.nc", self.product_class, self.variables, self.extent, self.identity)

    def listed(self, dataset: str = DATASET) -> set[str]:
        """Return the days the store lists as lost for `dataset`."""
        return {day for name, day in self.lost_days if name == dataset}


@dataclass(frozen=True)
class FileNeed:
    """One source file a request needs: its identity and the mark the source gives it now."""

    name: str
    days: tuple[str, str]
    mark: str | None
    dataset: str = DATASET
    area: str = AREA


@dataclass(frozen=True)
class Request:
    """What a request asks for: its days, its steps, its listed days, its files and its labels."""

    days: tuple[str, str] = JULY
    steps: tuple[MethodStep, ...] = ()
    lost_days: dict[str, tuple[str, ...]] = field(default_factory=dict)
    files: tuple[FileNeed, ...] = ()
    value_versions: dict[str, Any] | None = None
    product_class: str = "grid"
    variables: tuple[str, ...] = ("rain",)

    def needed(self) -> set[date]:
        """Return the UTC days the requested periods need."""
        return set(_days(day_of(self.days[0]), day_of(self.days[1])))

    def labels(self) -> dict[str, Any]:
        """Return the current labels of the options used and the shared code."""
        return current_value_versions(self.steps) if self.value_versions is None else self.value_versions


def make_store(
    *,
    days: tuple[str, str] = JULY,
    listed: Sequence[str] = (),
    absent: Sequence[str] = (),
    marks: dict[str, str | None] | None = None,
    position: str = "interval_start",
    steps: Sequence[MethodStep] = (),
    mark: str = MARK,
    dataset: str = DATASET,
    area: str = AREA,
    variables: tuple[str, ...] = ("rain",),
    product_class: str = "grid",
) -> StoredProduct:
    """Return a made-up store of one dataset over `days`, with one file for each day.

    `listed` names days the project accepts as lost: only those inside the days read reach the
    record, as the writer of a product would state them. `absent` names file names the store
    does not hold, and `marks` gives a file its own mark.
    """
    first, last = day_of(days[0]), day_of(days[1])
    span = {"valid_time": [_stamp(first, position, opening=True), _stamp(last, position, opening=False)]}
    read = span_days(span, position=position, timestep="P1D")
    assert read is not None
    inside = [day.isoformat() for day in _days(*read)]
    stated = sorted(set(listed) & set(inside))
    entries = [
        Retrieval(
            uri=f"https://example.org/{name}",
            retrieved_at=STAMP,
            byte_length=10,
            sha256="0" * 64,
            dataset=dataset,
            name=name,
            days=(day, day),
            area=area,
            mark=(marks or {}).get(name, mark),
        )
        for day in inside
        for name in (f"{day}.nc",)
        if name not in absent
    ]
    identity = derive(
        [Parent(Identity.from_source(SourceEntry(dataset, "1", "observed"), variables), span)],
        list(steps),
        variables=variables,
        extent=span,
    )
    return StoredProduct(
        product_class=product_class,
        variables=variables,
        extent=span,
        identity=identity,
        position=position,
        value_versions=current_value_versions(steps),
        source_files=tuple(source_files(entries)),
        lost_days=tuple((dataset, day) for day in stated),
    )


def july_files(
    *,
    extra: Sequence[str] = (),
    mark: str = MARK,
    dataset: str = DATASET,
    area: str = AREA,
) -> tuple[FileNeed, ...]:
    """Return the files of July a request needs, each with its mark now."""
    days = _days(date(2026, 7, 1), date(2026, 7, 31))
    return tuple(
        FileNeed(f"{day.isoformat()}.nc", (day.isoformat(), day.isoformat()), mark, dataset, area) for day in days
    ) + tuple(FileNeed(name, (name[:10], name[:10]), mark, dataset, area) for name in extra)


def july_with_twelve_listed(position: str, *, also_eleven: bool = False) -> StoredProduct:
    """A store of July made with 12 July listed and its file absent.

    The file of 12 July is needed only for stamps at the end of the interval, and not even then
    when 11 July is listed as well.
    """
    listed = ("2026-07-12", "2026-07-11") if also_eleven else ("2026-07-12",)
    return make_store(listed=listed, absent=("2026-07-12.nc",), position=position)


def july_with_august_listed() -> StoredProduct:
    """A store of July, for stamps at the end, made with 1 August listed and its file absent.

    Its lost days do not hold 1 August, which lies outside the days read, and the file of
    1 August is needed for the last period of 31 July.
    """
    return make_store(listed=("2026-08-01",), absent=("2026-08-01.nc",), position="interval_end")


def _file_needed(days: tuple[str, str], needed: set[date], listed: set[date], offset: int | None) -> bool:
    for day in _days(day_of(days[0]), day_of(days[1])):
        if day in needed and day not in listed:
            return True
        if offset is not None:
            other = day + timedelta(days=offset)
            if other in needed and other not in listed:
                return True
    return False


def _value_versions_match(stored: StoredProduct, request: Request, declared: RelationDeclaration) -> bool:
    relation = declared.fields["value_versions"]
    if relation == "not_compared":
        return True
    wanted = request.labels()
    scope = declared.scopes.get("value_versions")
    held_options = {(entry["decision"], entry["option"]): entry["labels"] for entry in stored.value_versions["options"]}
    wanted_options = {(entry["decision"], entry["option"]): entry["labels"] for entry in wanted["options"]}
    if scope == "used_options_and_shared":
        held_options = {key: value for key, value in held_options.items() if key in wanted_options}
    if set(held_options) != set(wanted_options):
        return False
    for key, labels in wanted_options.items():
        recorded = held_options.get(key, [])
        if recorded != labels:
            return False
        if len(recorded) != 1 or recorded[0] is None:
            return False
    held_shared, wanted_shared = stored.value_versions["shared"]["labels"], wanted["shared"]["labels"]
    return held_shared == wanted_shared and len(wanted_shared) == 1 and wanted_shared[0] is not None


def _lost_days_match(stored: StoredProduct, request: Request, declared: RelationDeclaration) -> bool:
    relation = declared.fields["lost_days"]
    if relation == "not_compared":
        return True
    scope = declared.scopes.get("lost_days")
    needed = request.needed()
    datasets = {dataset for dataset, _ in stored.lost_days} | set(request.lost_days)
    for dataset in datasets:
        held = {day_of(day) for day in stored.listed(dataset)}
        wanted = {day_of(day) for day in request.lost_days.get(dataset, ())}
        if scope == "requested_days":
            held &= needed
            wanted &= needed
        if relation == "contains":
            if not wanted <= held:
                return False
        elif held != wanted:
            return False
    return True


def _files_match(stored: StoredProduct, request: Request, declared: RelationDeclaration) -> bool:
    relation = declared.fields["source_files"]
    if relation == "not_compared":
        return True
    scope = declared.scopes.get("source_files")
    offset = declared.lost_day_files.get(stored.position)
    needed = request.needed()
    for need in request.files:
        listed = {day_of(day) for day in stored.listed(need.dataset)}
        if scope == "needed_files" and not _file_needed(need.days, needed, listed, offset):
            continue
        held = [
            entry["mark"]
            for group in stored.source_files
            for entry in group["files"]
            if group["dataset"] == need.dataset
            and group["area"] == need.area
            and tuple(group["days"]) == need.days
            and entry["name"] == need.name
        ]
        if need.mark is None or not held:
            return False
        if relation == "contains" and any(mark != need.mark for mark in held):
            return False
        if relation == "exact" and held != [need.mark]:
            return False
    return True


def serves(stored: StoredProduct, request: Request, declared: RelationDeclaration) -> bool:
    """Return whether `stored` serves `request`, reading every rule from `declared`."""
    pair = (stored.product_class, request.product_class)
    if pair[0] != pair[1] and pair not in declared.class_exceptions:
        return False
    if declared.fields["product_class"] != "not_compared" and stored.product_class != request.product_class:
        return False
    if not _value_versions_match(stored, request, declared):
        return False
    if not _lost_days_match(stored, request, declared):
        return False
    return _files_match(stored, request, declared)


def _single(value: Any) -> Any:
    if isinstance(value, dict):
        values = set(value.values())
        return next(iter(values)) if len(values) == 1 else None
    return value


def read_store(path: str | Path) -> StoredProduct:
    """Read the facts of a stored product from its record and its artifact."""
    from hydro_fetch.product.identity import reconstruct_identity
    from hydro_fetch.product.profile import load_profile
    from hydro_fetch.product.projection import read_parent

    root = read_parent(path).root
    if root is None:
        raise ValueError(f"{path}: holds no record")
    profile = load_profile()
    fields = {name: json.loads(root[name]) for name in profile.fields if name in root}
    with open_artifact(path) as data:
        variables = tuple(str(name) for name in data.data_vars)
    return StoredProduct(
        product_class=fields["product_class"],
        variables=variables,
        extent=fields["retrieved_span"],
        identity=reconstruct_identity(path),
        position=_single(fields.get("time_stamp_position")),
        value_versions=fields["value_versions"],
        source_files=tuple(fields["source_files"]),
        lost_days=tuple((entry["dataset"], entry["day"]) for entry in fields["lost_days"]),
    )
