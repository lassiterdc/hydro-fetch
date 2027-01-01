"""Group the files a request needs into the units that are downloaded and recorded together.

``query`` says what to read, each adapter names the files of it and their unit, and the plan holds
them. Units are made from a mapping of names, so a name stands in one unit only, and equal inputs
give equal bytes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from hydro_fetch.acquisition.source import Adapter, Found, FoundFile, adapter_for, write_atomic
from hydro_fetch.failures import ConfigurationError, Problem, RetrievalError
from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.query.request import Request

__all__ = ["make_plan", "write_plan"]

_SCHEMA = 1
_UNIT = re.compile(r"[A-Za-z0-9_-]+")


def make_plan(
    request: Request,
    found: Iterable[Found],
    days: Mapping[str, Iterable[date]],
    *,
    adapter_of: Callable[[str], Adapter] = adapter_for,
) -> dict[str, Any]:
    """Return the plan that reads ``days`` of each entry of ``request`` from the ``found`` files.

    A unit holds its name, dataset, files, the days it serves and ``most_bytes``, the sum of the
    listed lengths or upper bounds of its files.
    """
    looked = {(item.dataset, item.station): item for item in found}
    made: dict[str, Adapter] = {}
    needed: dict[tuple[str, str], tuple[FoundFile, set[date]]] = {}
    for label, wanted in days.items():
        for (dataset, station), reads in request.reads(label, wanted).items():
            listed = looked.get((dataset, station))
            if listed is None:
                raise ConfigurationError([Problem("found", "no look-up is given for the dataset", (dataset, station))])
            adapter = made.get(dataset) or made.setdefault(dataset, adapter_of(dataset))
            by_name = {item.name: item for item in listed.files}
            read = set(reads.days)
            for name in adapter.needed(reads, listed):
                item = by_name.get(name)
                if item is None:
                    raise RetrievalError(f"{dataset}: the needed file {name!r} is not listed")
                needed.setdefault((dataset, name), (item, set()))[1].update(read.intersection(item.days))

    units: dict[str, dict[str, Any]] = {}
    for (dataset, name), (item, served) in sorted(needed.items()):
        unit = made[dataset].unit_of(item)
        if not unit.startswith(dataset) or not _UNIT.fullmatch(unit):
            raise ValueError(f"{dataset}: {unit!r} is not a unit name of the dataset")
        entry = units.setdefault(unit, {"dataset": dataset, "files": [], "days": set(), "most_bytes": 0})
        if entry["dataset"] != dataset:
            raise ValueError(f"the unit {unit!r} is named by {entry['dataset']} and {dataset}")
        size = item.length if item.length is not None else item.most_bytes
        if size is None:
            raise RetrievalError(f"{dataset}: the file {name!r} has neither a length nor an upper bound")
        entry["files"].append(item.to_data())
        entry["days"].update(served)
        entry["most_bytes"] += size
    return {
        "schema": _SCHEMA,
        "units": [
            {"unit": unit, **entry, "days": sorted(day.isoformat() for day in entry["days"])}
            for unit, entry in sorted(units.items())
        ],
    }


def write_plan(plan: Mapping[str, Any], path: str | Path) -> None:
    """Write a plan as canonical JSON."""
    write_atomic(path, canonical_bytes(plan))
