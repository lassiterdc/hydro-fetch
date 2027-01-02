"""The resolved request: one complete, saved statement of what a project asks for, before any retrieval.

A request has four blocks. `products` is the first part: what every product is made from, over which
days and region, with the look-ups it rests on named by digest. `results` is the second part.
`contents` holds, by digest, what stands once beside them: the coverage listings and the names and
shapes of features. `handling` holds what changes no product. No root and no path is saved.

The days of each entry are worked out from the first part and the listings alone, so a saved request
can be narrowed without a project file, a registry or a new look-up.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pandas
import shapely
import yaml
from pydantic import ValidationError
from pyproj import CRS
from shapely.geometry import MultiPoint, MultiPolygon, Point, Polygon, mapping, shape

from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.product.canonical import canonical_bytes, canonical_json
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import Final, Identity, MethodStep, Parent, SourceEntry, merge
from hydro_fetch.product.options import (
    GIVES_PRODUCT,
    GIVES_RESULT,
    KnownIssueWarning,
    Registry,
    load_registry,
    margin_cells,
    margin_days,
    resolve,
)
from hydro_fetch.product.relation import declare_relation
from hydro_fetch.query.config import (
    Choice,
    FetchConfig,
    NamedPeriodTable,
    PeriodTable,
    PointsLocation,
    ProductEntry,
    StoreProduct,
)
from hydro_fetch.query.entries import Preserved, find_option, follow_entries, resolve_step
from hydro_fetch.query.extent import Extent, resolve_extent, widen
from hydro_fetch.query.project import (
    Project,
    StrictLoader,
    duplicate_problems,
    load_project,
    lookups,
)
from hydro_fetch.query.region import Features, Location, carry, read_features, read_location, region_on
from hydro_fetch.query.results import check_choices, check_pair, check_wanted, facts_of_request
from hydro_fetch.query.span import CoverageListing, DayState, InputDays, NeedState, input_days, product_day_state

__all__ = [
    "Reads",
    "Request",
    "first_part",
    "lookup_areas",
    "read_request",
    "resolve_project",
    "resolve_request",
]

_BLOCKS = ("contents", "handling", "products", "results")
_CALENDAR = ("P1M", "P1Y")
_POSITIONS = ("instantaneous", "interval_end", "interval_start")
# Two days in different months, by which a whole-period margin is told from a fixed number of days.
_PROBES = (date(2001, 3, 15), date(2001, 2, 10))
_DAY = timedelta(days=1)

_Listings = Mapping[tuple[str, str | None], CoverageListing]
_Lost = Mapping[str, set[date]]


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _plain(value: Any) -> Any:
    """Return `value` as the data it reads back as."""
    return json.loads(canonical_json(value))


def _texts(days: Iterable[date]) -> list[str]:
    return [day.isoformat() for day in days]


def _run(first: date, last: date) -> list[date]:
    return [first + _DAY * step for step in range((last - first).days + 1)]


def _whole(first: date, last: date, period: str | None) -> tuple[date, date]:
    """Widen a span to the whole months or years that hold it, for a calendar period."""
    if period == "P1M":
        after = last.replace(day=1) + timedelta(days=32)
        return first.replace(day=1), after.replace(day=1) - _DAY
    if period == "P1Y":
        return date(first.year, 1, 1), date(last.year, 12, 31)
    return first, last


def _duration(timestep: str) -> timedelta:
    """Read an ISO 8601 duration without years or months; `pandas.Timedelta` misreads fractions."""
    date_part, _, time_part = timestep[1:].partition("T")
    units = ({"W": "weeks", "D": "days"}, {"H": "hours", "M": "minutes", "S": "seconds"})
    return timedelta(
        **{
            names[unit]: float(number)
            for names, part in zip(units, (date_part, time_part), strict=True)
            for number, unit in re.findall(r"([0-9.]+)([A-Z])", part)
        }
    )


def _periods(first: date, last: date, timestep: str) -> Iterator[tuple[date, date]]:
    """Yield the periods a product is made in that touch the span: months, years or single days."""
    day = first
    while day <= last:
        start, end = _whole(day, day, timestep if timestep in _CALENDAR else None)
        yield start, end
        day = end + _DAY


def _widened(margins: Sequence[Mapping[str, Any]], first: date, last: date) -> tuple[date, date]:
    """Apply the margins of the steps between a product and one of its inputs, in that order."""
    for margin in margins:
        if "whole_period" in margin:
            first, last = _whole(first, last, margin["whole_period"])
        else:
            first -= _DAY * margin["days_before"]
            last += _DAY * margin["days_after"]
    return first, last


# ---------------------------------------------------------------- the days of the first part


class _Days:
    """The days of the entries of a first part, from its inputs, the listed days and the listings."""

    def __init__(self, entries: Mapping[str, Any], listings: _Listings, lost: _Lost) -> None:
        self.entries = entries
        self.listings = listings
        self.lost = lost

    def leaves(
        self, label: str, top: str, first: date, last: date
    ) -> Iterator[tuple[str, str | None, date, InputDays]]:
        """Yield what each dataset and station behind `label` needs, when `top` asks for first to last."""
        for _, dataset, station, record, need, _ in self.walk(label, top, first, last):
            yield dataset, station, date.fromisoformat(record["first_day"]), self._needs(dataset, station, record, need)

    def walk(
        self,
        label: str,
        top: str,
        first: date,
        last: date,
        path: tuple[tuple[str, Mapping[str, Any]], ...] = (),
    ) -> Iterator[
        tuple[str, str, str | None, Mapping[str, Any], list[date], tuple[tuple[str, Mapping[str, Any]], ...]]
    ]:
        """Yield each entry, dataset and station behind `label` with its record and its needed days.

        The last item is the way from `top` to that entry: each reading entry with its record of the
        entry it reads.
        """
        for record in self.entries[label]["inputs"]:
            if "label" in record:
                yield from self.walk(
                    record["label"],
                    top,
                    *_widened(record["margins"], first, last),
                    (*path, (label, record)),
                )
        for found in self._own(label, top, first, last):
            yield label, *found, path

    def _own(
        self, label: str, top: str, first: date, last: date
    ) -> Iterator[tuple[str, str | None, Mapping[str, Any], list[date]]]:
        """Yield what the datasets `label` names itself need."""
        outer = self.entries[top]["stations"]
        datasets: dict[str, list[Mapping[str, Any]]] = {}
        for record in self.entries[label]["inputs"]:
            if "dataset" in record:
                datasets.setdefault(record["dataset"], []).append(record)
        for dataset, records in datasets.items():
            record = records[0]
            need = _run(*_widened(record["margins"], first, last))
            own = [item["station"] for item in records if item["station"] is not None]
            stations: list[str | None] = list(dict.fromkeys([*own, *(item["id"] for item in outer)])) or [None]
            for station in stations:
                yield dataset, station, record, need

    def _needs(self, dataset: str, station: str | None, record: Mapping[str, Any], need: list[date]) -> InputDays:
        """Say which files of one dataset and station are waited for and read for the needed days."""
        return input_days(
            self.listings[dataset, station],
            need,
            self.lost.get(dataset, set()),
            record["closing_file"],
            date.fromisoformat(record["first_day"]),
        )

    def _state(
        self, label: str, period: tuple[date, date]
    ) -> tuple[NeedState, list[tuple[str, str | None, date]], bool]:
        """The state of one period, the days that would have to be looked up and whether one is unanswered."""
        leaves = list(self.leaves(label, label, *period))
        state = product_day_state(needs for _, _, _, needs in leaves)
        unknown: list[tuple[str, str | None, date]] = []
        unanswered = False
        for dataset, station, first_day, needs in leaves:
            listing = self.listings[dataset, station]
            for day in needs.awaited:
                found = listing.days.get(day)
                if day >= first_day and found not in (DayState.published, DayState.not_published):
                    unknown.append((dataset, station, day))
                    unanswered = unanswered or found is DayState.unanswered
        return state, unknown, unanswered

    def entry(self, label: str, first: date | None, last: date | None) -> dict[str, Any]:
        """Return the `days` of one entry, writing out an omitted day, or refuse the span."""
        timestep = self.entries[label]["timestep"]
        behind = self._behind(label)
        where = f"products.{label}.time"
        if first is None:
            early = [
                Problem(
                    where,
                    f"the first day is omitted and the listing of {_name(dataset, station)} begins after the "
                    f"first day of the dataset; look up {first_day.isoformat()} to "
                    f"{(self.listings[dataset, station].first - _DAY).isoformat()}",
                    self.listings[dataset, station].first.isoformat(),
                )
                for dataset, station, first_day in behind
                if self.listings[dataset, station].first > first_day
            ]
            if early:
                raise ConfigurationError(early)

        low = first if first is not None else min(self.listings[d, s].first for d, s, _ in behind)
        high = last if last is not None else max(low, *(self.listings[d, s].last for d, s, _ in behind))
        states = {period: self._state(label, period) for period in _periods(low, high, timestep)}
        made = [period for period, (state, _, _) in states.items() if state is NeedState.published]
        if last is None:
            after = [found for period, found in states.items() if not made or period > made[-1]]
            if any(unanswered for _, _, unanswered in after):
                self._refuse_unknown(where, after, "an unanswered day follows the last day that can be made")
        if not made:
            self._refuse_unknown(where, states.values(), "the span has an unknown day")
            raise ConfigurationError([_nothing(where, first, last)])

        asked_first = first if first is not None else made[0][0]
        asked_last = last if last is not None else made[-1][1]
        covered = list(_periods(asked_first, asked_last, timestep)) if asked_first <= asked_last else []
        inside = [states[period] for period in covered]
        if any(state is NeedState.unknown for state, _, _ in inside):
            self._refuse_unknown(where, inside, "the span has an unknown day")
        if not any(state is NeedState.published for state, _, _ in inside):
            raise ConfigurationError([_nothing(where, first, last)])

        sorted_days: dict[NeedState, list[str]] = {state: [] for state in NeedState}
        for period, (state, _, _) in zip(covered, inside, strict=True):
            sorted_days[state].extend(_texts(_run(*period)))
        return {
            "asked": _texts((asked_first, asked_last)),
            "covered": _texts((covered[0][0], covered[-1][1])),
            "published": sorted_days[NeedState.published],
            "not_published": sorted_days[NeedState.not_published],
            "accepted_as_lost": sorted_days[NeedState.accepted_as_lost],
        }

    def _behind(self, label: str) -> list[tuple[str, str | None, date]]:
        """Each dataset, station and first day behind one entry."""
        probe = date(2001, 1, 1)
        return list(dict.fromkeys((d, s, f) for d, s, f, _ in self.leaves(label, label, probe, probe)))

    @staticmethod
    def _refuse_unknown(where: str, states: Iterable[tuple[Any, list[Any], bool]], why: str) -> None:
        """Refuse with the days to look up, when the states hold any."""
        days: dict[tuple[str, str | None], set[date]] = {}
        for _, unknown, _ in states:
            for dataset, station, day in unknown:
                days.setdefault((dataset, station), set()).add(day)
        if days:
            raise ConfigurationError(
                [
                    Problem(where, f"{why}; look up {_name(*key)} on these days", ", ".join(_texts(sorted(found))))
                    for key, found in sorted(days.items(), key=lambda item: (item[0][0], item[0][1] or ""))
                ]
            )

    def inputs(self, label: str) -> list[dict[str, Any]]:
        """Return the inputs of one entry with the days they are read over."""
        first, last = (date.fromisoformat(text) for text in self.entries[label]["days"]["covered"])
        found = {(d, s): self._needs(d, s, r, need) for d, s, r, need in self._own(label, label, first, last)}
        records = []
        for record in self.entries[label]["inputs"]:
            record = {**record, "days": _texts(_widened(record["margins"], first, last))}
            if "dataset" in record:
                needs = found[record["dataset"], record["station"]]
                record["read"] = _texts(needs.read)
                record["listed"] = _texts(needs.listed)
                record["listed_after"] = _texts(needs.listed_after)
            records.append(record)
        return records

    def listed(self, label: str, field: str = "listed") -> dict[str, list[str]]:
        """Return the listed days behind one entry, by dataset: needed ones, or `listed_after`."""
        first, last = (date.fromisoformat(text) for text in self.entries[label]["days"]["covered"])
        days: dict[str, set[date]] = {}
        for dataset, _, _, needs in self.leaves(label, label, first, last):
            days.setdefault(dataset, set()).update(getattr(needs, field))
        return {dataset: _texts(sorted(found)) for dataset, found in sorted(days.items()) if found}

    def finish(self, asked: Mapping[str, tuple[date | None, date | None]]) -> dict[str, list[dict[str, str]]]:
        """Put the days and inputs of every entry in place and return the listed days of them all.

        `lost_days` are the listed days needed. `listed_after` are the listed days whose files close a
        needed day, over every span an entry is read, also by the entries that read it.
        """
        problems: list[Problem] = []
        for label, (first, last) in asked.items():
            try:
                self.entries[label]["days"] = self.entry(label, first, last)
            except ConfigurationError as error:
                problems.extend(error.problems)
        if problems:
            raise ConfigurationError(problems)
        listed = {}
        for key, field in (("lost_days", "listed"), ("listed_after", "listed_after")):
            found = {
                (dataset, day) for label in asked for dataset, days in self.listed(label, field).items() for day in days
            }
            listed[key] = [{"dataset": dataset, "day": day} for dataset, day in sorted(found)]
        inputs = {label: self.inputs(label) for label in asked}
        for label, records in inputs.items():
            self.entries[label]["inputs"] = records
        return listed


def _name(dataset: str, station: str | None) -> str:
    return dataset if station is None else f"{dataset} at station {station}"


def _nothing(where: str, first: date | None, last: date | None) -> Problem:
    stated = f"{first.isoformat() if first else 'open'} to {last.isoformat() if last else 'open'}"
    return Problem(where, "no day of the span can be made", stated)


class Reads(NamedTuple):
    """The days whose files of one dataset and station are read, and the region on the grid of the dataset."""

    days: tuple[date, ...]
    region: Mapping[str, Any]


# ---------------------------------------------------------------- the choices and regions of the entries


@dataclass(frozen=True)
class _Product:
    """What an entry gives to the entries that read it."""

    grid: Grid | str  # the grid, "none" or "unknown"
    region_grid: Grid | None  # the grid the region of the entry is chosen on
    area: dict[str, Any]  # the region, with its coordinate system
    keys: tuple[str, ...]  # the keys of its last entries
    sources: tuple[SourceEntry, ...]
    steps: tuple[MethodStep, ...]
    main_datasets: tuple[str, ...]
    pairs: frozenset[str]  # the preserved pairs of its steps and those of its inputs


def _one_grid(grids: Sequence[Grid | str]) -> Grid | str:
    return grids[0] if len(set(grids)) == 1 else "unknown"


def _area(geometry: Any, crs: str) -> dict[str, Any]:
    return _plain({"crs": crs, "geometry": mapping(geometry)})


class _FirstPart:
    """Builds the first part of one project."""

    def __init__(self, project: Project, registry: Registry) -> None:
        self.project = project
        self.config = project.config
        self.registry = registry
        self.contents: dict[str, Any] = {}
        self.entries: dict[str, Any] = {}
        self.built: dict[str, _Product] = {}
        self.problems: list[Problem] = []
        self.outside: ProcessingError | None = None
        dumped = self.config.model_dump(by_alias=True, include={"products"})["products"]
        self.followed = follow_entries(dumped, registry=registry)[0]
        self.full = self.config.extent is Extent.full_domain
        self.location: Location | None = None
        self.buffer = None
        if self.config.location is not None and project.paths.location is not None:
            kind = "points" if isinstance(self.config.location, PointsLocation) else "polygon"
            self.location = read_location(project.paths.location, kind)
            self.buffer = self.config.location.buffer

    def build(self, label: str) -> _Product | None:
        """Build the entry and those it reads; gather its problems and return None when it has any."""
        if label not in self.built:
            entry = self.config.products[label]
            reads = [entry.input] if entry.input is not None else []
            reads += [target for step in entry.steps for target in step.inputs.values()]
            built = [self.build(target) for target in reads]  # all of them, so every problem is gathered
            if None in built:
                return None
            try:
                self.built[label] = self._entry(label, entry)
            except ConfigurationError as error:
                self.problems.extend(
                    Problem(f"products.{label}: {item.where}", item.message, item.value) for item in error.problems
                )
                return None
            except ProcessingError as error:
                self.outside = self.outside or ProcessingError(f"products.{label}: {error}")
                return None
        return self.built.get(label)

    def _domain(self, datasets: Sequence[str]) -> tuple[str, Any]:
        """Return the coordinate system the datasets share and the union of their full domains."""
        areas = []
        for name in sorted(datasets):
            dataset = self.registry.datasets[name]
            areas.append(dataset.grid.area() if dataset.grid is not None else dataset.full_domain)
        systems = sorted({area["crs"] for area in areas})
        if len(systems) != 1:
            raise ConfigurationError(
                [Problem("extent", "no option tells the grid and the main inputs share no coordinate system", systems)]
            )
        return systems[0], shapely.union_all([shape(area["geometry"]) for area in areas])

    def _region(self, grid: Grid | None, product_grid: Grid | str, datasets: Sequence[str]) -> dict[str, Any]:
        """Return the grid, extent and region of one entry."""
        if self.full:
            if grid is not None:
                area = _plain(grid.area())
            else:
                crs, geometry = self._domain(datasets)
                area = _area(geometry, crs)
            return {"extent": Extent.full_domain.value, "fill": 1.0, "area": area, "rule": "the full domain"}
        stated = self.config.extent
        if grid is None:
            if stated is None:
                raise ConfigurationError(
                    [Problem("extent", "no option tells the grid, so the extent must be stated", product_grid)]
                )
            crs, domain = self._domain(datasets)
            gridded = [self.registry.datasets[name].grid for name in sorted(datasets)]
            min_x, min_y, max_x, max_y = domain.bounds
            grid = next((item for item in gridded if item is not None), None) or Grid(
                crs, (min_x, max_x), (min_y, max_y), 1, 1
            )
        region = region_on(self.location, self.buffer, grid) if self.location is not None else None
        # Refuses when there is no region, since the extent here is not the full domain.
        resolved = resolve_extent(stated, region, grid)
        assert region is not None
        return {
            "extent": resolved.choice.value,
            "fill": resolved.fill,
            "area": _area(resolved.geometry, grid.crs),
            "rule": region.rule,
        }

    def _onto(self, area: Mapping[str, Any], source: Grid | None, grid: Grid, cells: int) -> dict[str, Any]:
        """Carry a region to the grid of an input and widen it by the margin cells of its role there."""
        geometry = shape(area["geometry"])
        if grid != source:
            geometry = carry(geometry, area["crs"], grid)
        return _area(widen(geometry, grid, cells), grid.crs)

    def _input_area(
        self, area: Mapping[str, Any], source: Grid | None, target: Grid | str, cells: int
    ) -> tuple[dict[str, Any], Grid | None]:
        """Return the region an input is read over and the grid it is on."""
        if isinstance(target, Grid):
            if self.full:
                return _plain(target.area()), target
            return self._onto(area, source, target, cells), target
        if cells and not self.full:
            raise ConfigurationError([Problem("margins", "a margin of cells needs a known grid", cells)])
        return dict(area), source

    def _margin(self, step: MethodStep, role: str) -> dict[str, Any]:
        spans = [margin_days(step, role, (probe, probe), registry=self.registry) for probe in _PROBES]
        offsets = [
            ((probe - first).days, (last - probe).days) for probe, (first, last) in zip(_PROBES, spans, strict=True)
        ]
        if offsets[0] == offsets[1]:
            return {"days_before": offsets[0][0], "days_after": offsets[0][1]}
        first = spans[0][0]
        return {"whole_period": "P1Y" if first.month == 1 else "P1M"}

    def _entry(self, label: str, entry: ProductEntry) -> _Product:
        registry = self.registry
        calendar = {"Y", "M"}.intersection(entry.timestep.partition("T")[0])
        if calendar and entry.timestep not in _CALENDAR:
            raise ConfigurationError(
                [
                    Problem(
                        "timestep", "of the steps in months or years, only P1M and P1Y can be resolved", entry.timestep
                    )
                ]
            )
        followed = self.followed.get(label)
        if followed is None:
            raise ConfigurationError([Problem("datasets", "the datasets give different kinds", entry.datasets)])
        parent = self.built[entry.input] if entry.input is not None else None
        datasets = () if parent else tuple(entry.datasets or ())
        sources = [
            SourceEntry(name, str(registry.datasets[name].version), registry.datasets[name].arose) for name in datasets
        ]
        main_datasets = parent.main_datasets if parent else datasets

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", KnownIssueWarning)
            steps = [resolve_step(s.decision, s.option, s.settings, registry=registry) for s in entry.steps]
        options = [registry.decisions[step.decision].options[step.option] for step in steps]
        given = next((s.settings["timestep"] for s in reversed(steps) if "timestep" in s.settings), None)
        if given is not None and given != entry.timestep:
            raise ConfigurationError(
                [Problem("timestep", f"the steps give the time step {given}, and the entry names", entry.timestep)]
            )

        # The grid before each step, and after the last.
        grids: list[Grid | str] = [
            parent.grid if parent else _one_grid([registry.datasets[name].grid or "none" for name in datasets])
        ]
        region_grid = parent.region_grid if parent else (grids[0] if isinstance(grids[0], Grid) else None)
        for stated, option in zip(entry.steps, options, strict=True):
            result = option.result_grid
            assert result is not None  # a supported option for a product states one
            if result.kind == "input":
                grid = self.built[stated.inputs[result.role]].grid if result.role in stated.inputs else grids[-1]
            elif result.grid is not None:
                grid = result.grid
            else:
                grid = result.kind
            grids.append(grid)
            if isinstance(grid, Grid):
                region_grid = grid
            elif grid == "unknown":
                region_grid = None

        region = self._region(region_grid, grids[-1], main_datasets)

        # Walk back from the product: each step reads its inputs over its margins.
        area, on = region["area"], region_grid
        margins: list[dict[str, Any]] = []
        cells = 0
        side: list[list[dict[str, Any]]] = [[] for _ in steps]
        features: dict[str, Any] | None = None
        for index in reversed(range(len(steps))):
            step, option, stated = steps[index], options[index], entry.steps[index]
            for role, target in stated.inputs.items():
                other = self.built[target]
                role_cells = margin_cells(step, role, registry=registry)
                # An entry read over the full domain is read over its own, whatever its grid.
                read = other.area if self.full else self._input_area(area, on, other.grid, role_cells)[0]
                record = {"label": target, "role": role, "cells": role_cells}
                record["margins"] = [*margins, self._margin(step, role)]
                if read != region["area"]:
                    record["region"] = read
                side[index].append(record)
            (main,) = set(option.margins) - set(stated.inputs)
            step_cells = margin_cells(step, main, registry=registry)
            if option.features is not None:
                features, steps[index] = self._features(label, entry, step, option.features, grids[index], area, on)
            area, on = self._input_area(area, on, grids[index], step_cells)
            margins.append(self._margin(step, main))
            cells += step_cells

        # The main input of the chain.
        inputs: list[dict[str, Any]] = []
        if parent:
            record = {"label": entry.input, "role": "input", "margins": margins, "cells": cells}
            if self.full:
                area = parent.area
            if area != region["area"]:
                record["region"] = area
            inputs.append(record)
        for name in datasets:
            dataset = registry.datasets[name]
            read = area
            if self.full:
                read = _plain(dataset.grid.area() if dataset.grid is not None else dataset.full_domain)
            elif dataset.grid is not None:
                read = self._onto(area, on, dataset.grid, 0)
            stations = [station.id for station in entry.stations or ()] or [None]
            for station in stations:
                record = {
                    "dataset": name,
                    "station": station,
                    "role": "source",
                    "margins": margins,
                    "cells": cells,
                    "closing_file": dataset.quantities[entry.quantity].closing_file,
                    "first_day": str(dataset.first_day),
                }
                if read != region["area"]:
                    record["region"] = read
                inputs.append(record)
        inputs += [record for records in side for record in records]

        # The keys the products will have.
        keys = tuple(sorted(source.key for source in sources)) if not parent else parent.keys
        all_sources = list(parent.sources if parent else sources)
        all_steps = list(parent.steps if parent else ())
        own: list[MethodStep] = []
        for index, (step, stated) in enumerate(zip(steps, entry.steps, strict=True)):
            main_role = "source" if index == 0 and not parent else "input"
            step_inputs = {main_role: keys}
            for role, target in stated.inputs.items():
                other = self.built[target]
                step_inputs[role] = other.keys
                all_sources.extend(other.sources)
                all_steps.extend(other.steps)
            keyed = MethodStep(step.decision, step.option, step.settings, step_inputs)
            own.append(keyed)
            all_steps.append(keyed)
            keys = (keyed.key,)
        reads = ([entry.input] if parent else []) + [target for step in entry.steps for target in step.inputs.values()]
        preserved = self.project.preserved
        pairs = frozenset(preserved.pairs.get(label, ()) if preserved is not None else ()).union(
            *(self.built[target].pairs for target in reads)
        )
        mark = Final((label,))
        identity = merge(
            [
                Parent(
                    Identity(
                        sources=tuple(replace(item, final=mark) for item in all_sources),
                        steps=tuple(replace(item, final=mark) for item in all_steps),
                    )
                )
            ]
        )

        kind = followed.kind
        record = {
            "quantity": entry.quantity,
            "class": entry.class_,
            "timestep": entry.timestep,
            "stations": [{"agency": s.agency.value, "id": s.id} for s in entry.stations or ()],
            "datum": followed.datum,
            "kind": {"kind": kind.kind, "time": kind.time},
            "unit": registry.units[kind.kind],
            "window_dependence": dict(declare_relation(identity.steps, registry=registry).window_dependence),
            "sources": [{**item.content(), "key": item.key} for item in identity.sources],
            "steps": [{**item.content(), "key": item.key} for item in identity.steps],
            "own_steps": [item.key for item in own],
            "grid": _grid_record(grids[-1]),
            "extent": region["extent"],
            "fill": region["fill"],
            "region": region["area"],
            "region_rule": region["rule"],
            "inputs": inputs,
        }
        if features is not None:
            record["features"] = features
        self.entries[label] = record
        return _Product(
            grid=grids[-1],
            region_grid=region_grid,
            area=region["area"],
            keys=keys,
            sources=identity.sources,
            steps=identity.steps,
            main_datasets=main_datasets,
            pairs=pairs,
        )

    def _features(
        self,
        label: str,
        entry: ProductEntry,
        step: MethodStep,
        wanted: Any,
        grid: Grid | str,
        area: Mapping[str, Any],
        on: Grid | None,
    ) -> tuple[dict[str, Any], MethodStep]:
        """Read the features a step takes and put their digest into its supplied setting."""
        if not isinstance(grid, Grid):
            raise ConfigurationError([Problem("features", "features need an input on a known grid", grid)])
        stated = entry.features
        assert stated is not None  # the model refuses a step for features without a feature file
        read, _ = self._input_area(area, on, grid, 0)
        found = read_features(
            self.project.paths.features[label],
            stated.name_column,
            stated.named_by,
            wanted.cells,
            grid,
            shape(read["geometry"]),
        )
        _check_class(entry.class_, found.shapes)
        self.contents[found.digest] = _plain(
            [{"name": name, "shape": mapping(item)} for name, item in zip(found.names, found.shapes, strict=True)]
        )
        record = {
            "digest": found.digest,
            "crs": found.crs,
            "name_column": stated.name_column,
            "named_by": found.named_by,
        }
        return record, replace(step, settings={**step.settings, wanted.setting: found.digest})


def _check_class(stated: str, shapes: Sequence[Any]) -> None:
    """Refuse a class that does not fit the shapes: points are series at points, areas are area series."""
    if all(isinstance(item, Point | MultiPoint) for item in shapes):
        wanted, kind = "time_series", "points"
    elif all(isinstance(item, Polygon | MultiPolygon) for item in shapes):
        wanted, kind = "area_series", "areas"
    else:
        message = "the file holds points and areas; give each kind a file and an entry of its own"
        raise ConfigurationError([Problem("features.file", message, stated)])
    if stated != wanted:
        raise ConfigurationError([Problem("class", f"features that are {kind} need the class {wanted}", stated)])


def _grid_record(grid: Grid | str) -> dict[str, Any] | None:
    if not isinstance(grid, Grid):
        return None
    return {"crs": grid.crs, "x": list(grid.x), "y": list(grid.y), "nx": grid.nx, "ny": grid.ny}


def _listings_for(
    project: Project, listings: Iterable[CoverageListing]
) -> dict[tuple[str, str | None], CoverageListing]:
    """Pick the listing of each look-up of the project; a listing nothing asks for is left out."""
    given: dict[tuple[str, str | None], list[CoverageListing]] = {}
    for listing in listings:
        given.setdefault((listing.dataset, listing.station), []).append(listing)
    picked: dict[tuple[str, str | None], CoverageListing] = {}
    problems: list[Problem] = []
    for row in lookups(project):
        found = given.get((row.dataset, row.station), [])
        if len(found) == 1:
            picked[row.dataset, row.station] = found[0]
        else:
            message = "no listing is given" if not found else "several listings are given"
            problems.append(Problem("coverage", f"{message} for {_name(row.dataset, row.station)}", len(found)))
    if problems:
        raise ConfigurationError(problems)
    return picked


def first_part(
    project: Project,
    listings: Iterable[CoverageListing],
    *,
    registry: Registry | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the first part of a project's request and the contents it names.

    The first part does not depend on wanted results, limits, left-out periods or flags. It is not
    a request: `resolve_request` gives that, and refuses what it cannot check.
    """
    registry = registry or load_registry()
    picked = _listings_for(project, listings)
    builder = _FirstPart(project, registry)
    for label in project.config.products:
        builder.build(label)
    if builder.problems:
        raise ConfigurationError(builder.problems)
    if builder.outside is not None:
        raise builder.outside

    lost: dict[str, set[date]] = {}
    for item in project.config.lost_days:
        lost.setdefault(item.dataset, set()).add(item.day)
    stated = project.config.time
    asked = (stated.first, stated.last) if stated is not None else (None, None)
    entries = builder.entries
    listed = _Days(entries, picked, lost).finish(dict.fromkeys(project.config.products, asked))

    coverage = []
    for (dataset, station), listing in sorted(picked.items(), key=lambda item: (item[0][0], item[0][1] or "")):
        content = _plain(listing.model_dump(mode="json"))
        digest = _digest(content)
        builder.contents[digest] = content
        coverage.append(
            {
                "dataset": dataset,
                "station": station,
                "first": content["first"],
                "last": content["last"],
                "looked_up_at": content["looked_up_at"],
                "digest": digest,
            }
        )
    products: dict[str, Any] = {"entries": entries, **listed, "coverage": coverage}
    if builder.location is not None:
        buffer = builder.buffer
        products["location"] = {
            "kind": builder.location.kind,
            "geometry": mapping(builder.location.geometry),
            "buffer": None if buffer is None else {"distance": buffer.distance, "unit": buffer.unit},
            "digest": builder.location.digest,
        }
    if project.preserved is not None:
        products["ledger"] = {
            "version": project.preserved.ledger.version,
            "pairs": {label: sorted(builder.built[label].pairs) for label in entries},
        }
    return _plain(products), builder.contents


def _choice(name: str, gives: str, settings: Mapping[str, Any], registry: Registry) -> dict[str, Any]:
    """Write an accepted name out as its decision and option with every setting."""
    found = find_option(name, gives, registry=registry)
    assert found is not None  # the check of the project has accepted the name
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", KnownIssueWarning)
        step = resolve(*found, dict(settings), registry=registry)
    return {"decision": step.decision, "option": step.option, "settings": step.settings}


def _read_table(path: Path) -> tuple[str, NamedPeriodTable]:
    """Return the digest and the content of a table of named periods, both from one read.

    The bytes are read as `load_project` reads them: a date stays a text and a key that stands
    twice is refused.
    """
    where = "wanted_results.periods"
    try:
        data = path.read_bytes()
        loader = StrictLoader(data.decode("utf-8"))
        try:
            node = loader.get_single_node()
            twice = [] if node is None else duplicate_problems(loader, node, (where,))
            if twice:
                raise ConfigurationError(
                    [Problem(item.where, f"{item.message} in {path.name}", item.value) for item in twice]
                )
            table = NamedPeriodTable.model_validate(None if node is None else loader.construct_document(node))
        finally:
            loader.dispose()
    except ConfigurationError:
        raise
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigurationError([Problem(where, f"the table cannot be read: {error}", str(path))]) from error
    return hashlib.sha256(data).hexdigest(), table


def _table_periods(project: Project, periods: Any, files: set[str]) -> list[Any]:
    """Write each period rule as stated and each table of named periods with its content and digest.

    The rows and the digest of a table agree also when its file was edited after the project was loaded.
    """
    written: list[Any] = []
    for item in periods if isinstance(periods, list) else [periods]:
        if isinstance(item, PeriodTable):
            digest, table = _read_table(project.paths.folder / item.table)
            files.add(digest)
            written.append({"digest": digest, "periods": table.model_dump(mode="json")["periods"]})
        else:
            written.append(item)
    return written


def _left_out(config: FetchConfig, labels: set[str], datasets: set[str]) -> list[dict[str, str]]:
    """Return each left-out period that applies to a result about `labels`, once."""
    found: list[dict[str, str]] = []
    for item in config.excluded_periods:
        if item.dataset in datasets or item.product in labels:
            record = item.model_dump(mode="json", exclude_none=True)
            if record not in found:
                found.append(record)
    return found


def _wanted_results(
    project: Project,
    entries: Mapping[str, Any],
    contents: Mapping[str, Any],
    registry: Registry,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return each wanted result written out alone, and the digests of the files only results use.

    A project with features is checked again, now that their names are known.
    """
    config = project.config
    names = {
        label: [item["name"] for item in contents[entry["features"]["digest"]]]
        for label, entry in entries.items()
        if "features" in entry
    }
    if names:
        products = config.model_dump(by_alias=True, include={"products"})["products"]
        problems: list[Problem] = []
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", KnownIssueWarning)
            for index, group in enumerate(config.wanted_results):
                for position, wanted in enumerate(group.wanted()):
                    answer = check_wanted(wanted, products, features=names, registry=registry)
                    assert answer is not None  # the first part has followed every entry
                    problems.extend(
                        Problem(
                            f"wanted_results.{index}.options.{position}",
                            f"group {index}, option {wanted.option!r}: {item.where}: {item.message}",
                            item.value,
                        )
                        for item in answer.problems
                    )
        if problems:
            raise ConfigurationError(problems)

    files: set[str] = set()
    written: list[dict[str, Any]] = []
    for wanted in config.results:
        labels = {
            label for value in wanted.products.values() for label in ([value] if isinstance(value, str) else value)
        }
        datasets = {source["dataset"] for label in labels for source in entries[label]["sources"]}
        alignment = None
        if wanted.alignment is not None:
            method, reducer = wanted.alignment.method, wanted.alignment.reducer
            alignment = {
                "to": wanted.alignment.to,
                "method": _choice(method.name, GIVES_PRODUCT, method.settings, registry),
                "reducer": _choice(reducer.name, GIVES_PRODUCT, reducer.settings, registry),
            }
        written.append(
            {
                "products": dict(wanted.products),
                **_choice(wanted.option, GIVES_RESULT, wanted.settings, registry),
                "periods": _table_periods(project, wanted.periods, files),
                "share": wanted.smallest_share,
                "limits": None if wanted.limits is None else wanted.limits.model_dump(mode="json"),
                "left_out": _left_out(config, labels, datasets),
                "flags": {name: flags for name, flags in config.quality_flags.items() if name in datasets},
                "alignment": alignment,
            }
        )
    return written, sorted(files)


def _sets(
    config: FetchConfig,
    entries: Mapping[str, Any],
    contents: Mapping[str, Any],
    registry: Registry,
) -> list[dict[str, Any]]:
    """Return each set written out, or refuse with every one that cannot fit.

    Only products of the project are held against each other here: no store is read.
    """
    written: list[dict[str, Any]] = []
    problems: list[Problem] = []

    def named(choice: str | Choice) -> tuple[str, Mapping[str, Any]]:
        return (choice, {}) if isinstance(choice, str) else (choice.name, choice.settings)

    def reference(item: str | StoreProduct) -> str | dict[str, str]:
        return item if isinstance(item, str) else item.model_dump(mode="json")

    for index, item in enumerate(config.comparisons):
        measures = [(measure.measure, measure.settings) for measure in item.measures]
        method, reducer = named(item.matching.method), named(item.matching.reducer)
        found = check_choices(measures, method, reducer, registry=registry)
        if not found:
            periods = item.periods if isinstance(item.periods, list) else [item.periods]
            record = {
                "name": item.name,
                "baseline": reference(item.baseline),
                "variants": [reference(variant) for variant in item.variants],
                "yardstick": None if item.yardstick is None else reference(item.yardstick),
                "periods": [period.model_dump(mode="json") for period in periods],
                "measures": [_choice(name, GIVES_RESULT, settings, registry) for name, settings in measures],
                "method": _choice(method[0], GIVES_PRODUCT, method[1], registry),
                "reducer": _choice(reducer[0], GIVES_PRODUCT, reducer[1], registry),
                "share": item.matching.smallest_share,
            }
            written.append(record)
            if isinstance(item.baseline, str):
                baseline = facts_of_request(item.baseline, entries, contents)
                for other in (*item.variants, item.yardstick):
                    if isinstance(other, str):
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore", KnownIssueWarning)
                            facts = facts_of_request(other, entries, contents)
                            found.extend(check_pair(baseline, facts, record, registry=registry))
        problems.extend(
            Problem(f"comparisons.{index}.{problem.where}", f"set {item.name!r}: {problem.message}", problem.value)
            for problem in found
        )
    if problems:
        raise ConfigurationError(problems)
    return written


def resolve_project(
    domain: str,
    project: str,
    listings: Iterable[CoverageListing],
    *,
    estate: str | Path | None = None,
    machine: str | None = None,
    registry: Registry | None = None,
    pre_refactor_method: bool = False,
    preserved_settings: Mapping[str, Mapping[str, Any]] | None = None,
) -> Request:
    """Read a project's files and resolve them with the listings of its look-ups into a request.

    With `pre_refactor_method=True` each step that has a preserved method is replaced by it, in
    entries and in their inputs, before settings, kinds and margins are checked.
    `preserved_settings` holds, by pair id, the settings only a preserved method has. The first
    part then states the ledger version and the pairs of each entry.
    """
    registry = registry or load_registry()
    preserved = Preserved(preserved_settings, registry=registry) if pre_refactor_method else None
    loaded = load_project(domain, project, estate=estate, machine=machine, registry=registry, preserved=preserved)
    return resolve_request(loaded, listings, registry=registry)


def resolve_request(
    project: Project,
    listings: Iterable[CoverageListing],
    *,
    registry: Registry | None = None,
) -> Request:
    """Resolve a checked project and the listings of its look-ups into a request.

    A set whose products of the project cannot fit is refused. No store is read.
    """
    config = project.config
    registry = registry or load_registry()
    products, contents = first_part(project, listings, registry=registry)
    wanted, files = _wanted_results(project, products["entries"], contents, registry)
    results = _plain(
        {
            "wanted": wanted,
            "sets": _sets(config, products["entries"], contents, registry),
            "deliveries": [item.model_dump(mode="json") for item in config.deliveries],
            "files": files,
        }
    )
    handling = _plain(
        {
            "raw_store": config.raw_store,
            "retain_raw": config.retain_raw,
            "stores": {store.name: store.store_class for store in project.stores},
            "accepted_changes": list(config.accepted_changes),
            "project_digest": hashlib.sha256((project.paths.folder / "fetch.yaml").read_bytes()).hexdigest(),
        }
    )
    return Request(
        {
            "products": {**products, "digest": _digest(products)},
            "results": {**results, "digest": _digest(results)},
            "contents": contents,
            "handling": handling,
        }
    )


@dataclass(frozen=True)
class Request:
    """A resolved request, held as the data its saved file holds. Do not change `document`."""

    document: Mapping[str, Any]

    @property
    def products_digest(self) -> str:
        """The digest of the products part of the request."""
        return self.document["products"]["digest"]

    @property
    def results_digest(self) -> str:
        """The digest of the results part of the request."""
        return self.document["results"]["digest"]

    def to_bytes(self) -> bytes:
        """The request as the bytes of its saved file."""
        return canonical_bytes(self.document)

    def save(self, path: str | Path) -> None:
        """Write the request under a temporary name and rename it, so a partial file is never read."""
        target = Path(path)
        temporary = target.with_name(f"{target.name}.tmp")
        try:
            temporary.write_bytes(self.to_bytes())
            os.replace(temporary, target)
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise

    def configuration(self) -> str:
        """Return the text a product records as its configuration: the first part and nothing else."""
        return canonical_json({key: value for key, value in self.document["products"].items() if key != "digest"})

    def _entry(self, label: str) -> Mapping[str, Any]:
        return self.document["products"]["entries"][label]

    def needs(self, label: str) -> dict[str, Any] | None:
        """Return the region and the days other entries read of `label`, or None."""
        # The verdict reads requests, so it is imported here.
        from hydro_fetch.query.verdict import input_need

        return input_need(self, label)

    def requested_extent(self, label: str, position: str) -> dict[str, Any]:
        """Return what was asked of an entry, per axis role, with time stamps at `position`."""
        if position not in _POSITIONS:
            raise ValueError(f"unknown time stamp position {position!r}")
        entry = self._entry(label)
        first, last = (date.fromisoformat(text) for text in entry["days"]["asked"])
        start = pandas.Timestamp(datetime.combine(first, time(), UTC))
        end = pandas.Timestamp(datetime.combine(last + _DAY, time(), UTC))
        timestep = entry["timestep"]
        step: Any
        if timestep in _CALENDAR:
            step = pandas.DateOffset(months=1) if timestep == "P1M" else pandas.DateOffset(years=1)
        else:
            step = _duration(timestep)
        bounds = (min(start + step, end), end) if position == "interval_end" else (start, max(end - step, start))
        return {
            "valid_time": [stamp.strftime("%Y-%m-%dT%H:%M:%SZ") for stamp in bounds],
            "horizontal": dict(entry["region"]),
        }

    def features(self, label: str) -> Features:
        """Return the saved names and shapes of the features of an entry, with their digest."""
        stated = self._entry(label).get("features")
        if stated is None:
            raise ConfigurationError([Problem(f"products.{label}.features", "the entry names no features", None)])
        content = self.document["contents"][stated["digest"]]
        return Features(
            names=tuple(item["name"] for item in content),
            shapes=tuple(shape(item["shape"]) for item in content),
            crs=stated["crs"],
            named_by=stated["named_by"],
            digest=stated["digest"],
        )

    def lost_days(self, label: str) -> dict[str, list[str]]:
        """Return the days a product of this entry accepts as lost, by dataset."""
        return self._days().listed(label)

    def steps(self, label: str) -> tuple[MethodStep, ...]:
        """Return the entry's own steps, with their settings and inputs, in the order applied."""
        entry = self._entry(label)
        found = {item["key"]: item for item in entry["steps"]}
        return tuple(
            MethodStep(**{name: value for name, value in found[key].items() if name != "key"})
            for key in entry["own_steps"]
        )

    def _days(self) -> _Days:
        products, contents = self.document["products"], self.document["contents"]
        listings = {
            (item["dataset"], item["station"]): CoverageListing.model_validate(contents[item["digest"]])
            for item in products["coverage"]
        }
        lost: dict[str, set[date]] = {}
        for item in (*products["lost_days"], *products["listed_after"]):
            lost.setdefault(item["dataset"], set()).add(date.fromisoformat(item["day"]))
        entries = {label: dict(entry) for label, entry in products["entries"].items()}
        return _Days(entries, listings, lost)

    def reads(self, label: str, days: Iterable[date]) -> dict[tuple[str, str | None], Reads]:
        """Return what is read of each dataset and station behind `label` to make `days` of it.

        A day stands for the whole product period that holds it. The days read include margins and
        closing days and leave out the files of days accepted as lost. The region also holds what the
        entries from `label` to the dataset read of each other beyond their own regions.
        """
        entry = self._entry(label)
        days = sorted(set(days))
        low, high = (date.fromisoformat(text) for text in entry["days"]["covered"])
        if days and (days[0] < low or days[-1] > high):
            raise ConfigurationError(
                [Problem(f"products.{label}.time", f"days outside the saved span {low} to {high}", days)]
            )
        work = self._days()
        read: dict[tuple[str, str | None], set[date]] = {}
        areas: dict[tuple[str, str | None], list[Mapping[str, Any]]] = {}
        for first, last in sorted({period for day in days for period in _periods(day, day, entry["timestep"])}):
            for owner, dataset, station, record, need, path in work.walk(label, label, first, last):
                # Nothing is lost to `input_days` here: a lost day has no file of its own to read, but
                # its file is still read when it closes a needed day.
                lost = work.lost.get(dataset, set())
                listing = work.listings[dataset, station]
                found = input_days(
                    listing, set(need) - lost, (), record["closing_file"], date.fromisoformat(record["first_day"])
                )
                # A lost closing day that is not published has no file to read unless the listing holds
                # one, which `judge_raw` counts.
                absent = {day for day in lost if listing.days.get(day) is not DayState.published}
                absent.difference_update(*(file.days for file in listing.files))
                read.setdefault((dataset, station), set()).update(set(found.read) - absent)
                known = areas.setdefault((dataset, station), [])
                area = _read_area(work.entries, owner, record, path)
                if area not in known:
                    known.append(area)
        return {key: Reads(tuple(sorted(found)), _union(areas[key])) for key, found in read.items() if found}

    def for_days(self, first: date, last: date) -> Request:
        """Return the same request for some of its days, without a new look-up."""
        if last < first:
            raise ConfigurationError([Problem("time", "the first day is after the last", (first, last))])
        work = self._days()
        outside = []
        for label, entry in work.entries.items():
            low, high = (date.fromisoformat(text) for text in entry["days"]["covered"])
            if first < low or last > high:
                outside.append(
                    Problem(f"products.{label}.time", f"days outside the saved span {low} to {high}", (first, last))
                )
        if outside:
            raise ConfigurationError(outside)
        listed = work.finish(dict.fromkeys(work.entries, (first, last)))
        products = {key: value for key, value in self.document["products"].items() if key != "digest"}
        products = _plain({**products, "entries": work.entries, **listed})
        return Request({**self.document, "products": {**products, "digest": _digest(products)}})


def _read_area(
    entries: Mapping[str, Any],
    owner: str,
    record: Mapping[str, Any],
    path: Sequence[tuple[str, Mapping[str, Any]]],
) -> Mapping[str, Any]:
    """Return the area a dataset record of `owner` is read over when the entries of `path` lead to it.

    An entry asked for more than its own region reads its inputs over that much more.
    """
    asked: Mapping[str, Any] | None = None
    for reader, step in path:
        own = entries[reader]
        asked = _extended(step.get("region", own["region"]), asked, own)
    own = entries[owner]
    return _extended(record.get("region", own["region"]), asked, own)


def _extended(area: Mapping[str, Any], asked: Mapping[str, Any] | None, entry: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return `area`, which `entry` reads for its own region, grown by how far `asked` of the entry lies beyond it.

    The distance is measured in the coordinates of `area`, so it does not depend on the cells of any grid.
    """
    if asked is None or entry["extent"] == Extent.full_domain:
        return area
    # A grid around the area, which tells `carry` the longitudes in use.
    west, south, east, north = shape(area["geometry"]).bounds
    around = Grid(area["crs"], (west - 10, east + 10), (south - 10, north + 10), 1, 1)

    def bounds(other: Mapping[str, Any]) -> tuple[float, ...]:
        geometry = shape(other["geometry"])
        if other["crs"] != around.crs:
            geometry = carry(geometry, other["crs"], around)
        return geometry.bounds

    inner, outer = bounds(entry["region"]), bounds(asked)
    beyond = max(0.0, inner[0] - outer[0], inner[1] - outer[1], outer[2] - inner[2], outer[3] - inner[3])
    if not beyond:
        return area
    return _area(shape(area["geometry"]).buffer(beyond, join_style="mitre"), area["crs"])


def _union(areas: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Return the one area, or the union of several areas of one coordinate system."""
    if len(areas) == 1:
        return areas[0]
    return _area(shapely.union_all([shape(area["geometry"]) for area in areas]), areas[0]["crs"])


def lookup_areas(
    project: Project, *, registry: Registry | None = None
) -> dict[str, tuple[float, float, float, float] | None]:
    """Return for each dataset a rectangle that holds all the project can read of it, before any look-up.

    It is the bounds of the regions of all entries, widened by the sum of all margins in cells of the
    dataset. None means the whole domain: a full-domain project, a dataset without a grid, or any
    region that is not in degrees.
    """
    registry = registry or load_registry()
    builder = _FirstPart(project, registry)
    for label in project.config.products:
        builder.build(label)
    if builder.problems:
        raise ConfigurationError(builder.problems)
    if builder.outside is not None:
        raise builder.outside
    entries = builder.entries
    work = _Days(entries, {}, {})
    probe = date(2001, 1, 1)
    areas: dict[str, list[Mapping[str, Any]]] = {}
    for label, entry in entries.items():
        through = [record["region"] for record in entry["inputs"] if "label" in record and "region" in record]
        for owner, dataset, _, record, _, path in work.walk(label, label, probe, probe):
            found = areas.setdefault(dataset, [])
            found += [_read_area(entries, owner, record, path), entry["region"], *through]
    cells = sum(max((record["cells"] for record in entry["inputs"]), default=0) for entry in entries.values())
    degrees = all(CRS.from_user_input(entry["region"]["crs"]).is_geographic for entry in entries.values())

    rectangles: dict[str, tuple[float, float, float, float] | None] = {}
    for dataset, found in sorted(areas.items()):
        grid = registry.datasets[dataset].grid
        if builder.full or not degrees or grid is None or not CRS.from_user_input(grid.crs).is_geographic:
            rectangles[dataset] = None
            continue
        west, south, east, north = shapely.total_bounds(
            [carry(shape(area["geometry"]), area["crs"], grid) for area in found]
        ).tolist()
        across, up = cells * (grid.x[1] - grid.x[0]) / grid.nx, cells * (grid.y[1] - grid.y[0]) / grid.ny
        rectangles[dataset] = (west - across, south - up, east + across, north + up)
    return rectangles


def read_request(path: str | Path) -> Request:
    """Read a saved request and check every digest."""
    source = Path(path)

    def refused(message: str, value: Any) -> ConfigurationError:
        return ConfigurationError([Problem("request", message, value)])

    try:
        document = json.loads(source.read_bytes())
        if sorted(document) != list(_BLOCKS):
            raise refused("the file is not a saved request", str(source))
        for block in ("products", "results"):
            content = {key: value for key, value in document[block].items() if key != "digest"}
            if _digest(content) != document[block]["digest"]:
                raise refused(f"the digest of {block} does not match its content", str(source))
        contents = document["contents"]
        for digest, content in contents.items():
            if _digest(content) != digest:
                raise refused("a content does not match its digest", digest)
        products = document["products"]
        named = [item["digest"] for item in products["coverage"]]
        named += [entry["features"]["digest"] for entry in products["entries"].values() if "features" in entry]
        missing = sorted(set(named) - set(contents))
        if missing:
            raise refused("a named content is missing", missing)
    except (OSError, KeyError, TypeError, AttributeError, ValueError, ValidationError) as error:
        raise refused(f"the file cannot be read: {error}", str(source)) from error
    return Request(document)
