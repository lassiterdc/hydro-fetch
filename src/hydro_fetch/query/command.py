"""Resolve a project into a request, save it and print it for a reader.

`python -m hydro_fetch.query.command DOMAIN PROJECT --coverage FILE [FILE ...] --output FILE [--check-stores]`

Each coverage file holds one listing as JSON. With `--check-stores` a verdict follows for each store of
the project and each entry; a store that cannot supply a product is an answer and no failure. Then each
set that names a product of another store is checked by the records of that store: an absent product is
named and refuses nothing, and a set that does not fit is refused. The status is 0, 1 for what an input of the user can remedy, or 3 for what the data makes impossible. A run refused
before the request is saved leaves no file; a store that cannot be read is named after it.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from shapely.geometry import shape

from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.product.options import Registry, load_registry
from hydro_fetch.query.project import Store, load_project
from hydro_fetch.query.request import Request, resolve_project, resolve_request
from hydro_fetch.query.results import check_sets
from hydro_fetch.query.span import CoverageListing

if TYPE_CHECKING:
    from hydro_fetch.query.verdict import Verdict

__all__ = ["main", "report"]

_DAY = timedelta(days=1)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """A wrong argument is a failure of configuration, not the status 2 of retrieval."""
        self.print_usage(sys.stderr)
        self.exit(ConfigurationError.exit_status, f"{self.prog}: error: {message}\n")


def _runs(days: Iterable[str]) -> str:
    """Write ordered ISO days with each unbroken run as its first and last day."""
    runs: list[list[date]] = []
    for text in days:
        day = date.fromisoformat(text)
        if runs and day - runs[-1][1] == _DAY:
            runs[-1][1] = day
        else:
            runs.append([day, day])
    return ", ".join(str(first) if first == last else f"{first} to {last}" for first, last in runs) or "none"


def _stated(value: Mapping[str, Any]) -> str:
    return json.dumps(value, sort_keys=True)


def report(request: Request) -> str:
    """Return the request as text for a reader."""
    lines: list[str] = []
    for label, entry in request.document["products"]["entries"].items():
        days = entry["days"]
        bounds = ", ".join(f"{value:g}" for value in shape(entry["region"]["geometry"]).bounds)
        lost = request.lost_days(label)
        lines += [
            f"product {label}: {entry['quantity']}, {entry['class']}, {entry['timestep']}",
            f"  region: {entry['extent']}, fill {entry['fill']:g}, {entry['region']['crs']} bounds {bounds}",
            f"  rule: {entry['region_rule']}",
            f"  days: asked {' to '.join(days['asked'])}, covered {' to '.join(days['covered'])}",
            f"  days to make: {_runs(days['published'])}",
            "  datasets: " + ", ".join(f"{item['dataset']} {item['version']}" for item in entry["sources"]),
            "  steps:" + ("" if entry["steps"] else " none"),
            *(f"    {item['decision']}={item['option']} {_stated(item['settings'])}" for item in entry["steps"]),
            f"  days not published: {_runs(days['not_published'])}",
            f"  days accepted as lost: {_runs(days['accepted_as_lost'])}",
            *(f"  listed days of {dataset} left out: {_runs(found)}" for dataset, found in lost.items()),
        ]
    results = request.document["results"]
    for title, key in (("wanted results", "wanted"), ("sets", "sets")):
        lines.append(f"{title}:" + ("" if results[key] else " none"))
        lines += [f"  {_stated(item)}" for item in results[key]]
    lines.append(f"products digest: {request.products_digest}")
    lines.append(f"results digest: {request.results_digest}")
    return "\n".join(lines)


def _verdict_report(store: Store, verdict: Verdict) -> str:
    """Return what one store can supply of one entry as text for a reader."""
    files = dict.fromkeys(path for found in verdict.held.values() for path in found)
    reasons: dict[str, list[str]] = {}
    for day in verdict.missing:
        reasons.setdefault(verdict.reasons[day], []).append(day)
    # The table compares one artifact with the whole span, so it gives no advice once every day is held.
    advised = verdict.table if verdict.missing else ()
    lines = [
        f"store {store.name} ({store.store_class}), product {verdict.label}:",
        f"  days held: {_runs(sorted(verdict.held))}",
        *(f"    {path}" for path in files),
        f"  days missing: {_runs(verdict.missing)}",
        *(f"    {reason}: {_runs(days)}" for reason, days in reasons.items()),
        f"  days not published: {_runs(verdict.not_published)}",
        f"  days accepted as lost: {_runs(verdict.accepted_as_lost)}",
        "  pieces of work: " + ("; ".join(_runs(piece) for piece in verdict.pieces) or "none"),
        *(f"  closest stored product differs in {row.field}: {row.advice}" for row in advised if row.matches is False),
    ]
    return "\n".join(lines)


def _check_stores(request: Request, stores: Sequence[Store], registry: Registry) -> None:
    """Print a verdict for each store and entry, then check the sets with products of other stores."""
    # Loaded here, so a run without the check does not import the reader of stored records.
    from hydro_fetch.query.verdict import judge, judge_raw

    needs = {label: request.needs(label) for label in request.document["products"]["entries"]}
    kept = request.document["handling"]["retain_raw"]
    if not stores:
        print("stores: none")
    unreadable: ProcessingError | None = None
    for store in stores:
        for label, need in needs.items():
            try:
                if store.store_class == "raw-retrieval":
                    # Its records belong to `acquisition`, which this package cannot import.
                    verdict = judge_raw(request, label, None, kept, need=need, registry=registry)
                else:
                    verdict = judge(request, label, store.root, need=need, registry=registry)
            except ProcessingError as error:
                print(f"store {store.name}, product {label}: no verdict")
                unreadable = error
                continue
            print(_verdict_report(store, verdict))
            if need is not None:
                print("  judged over the days and region its readers ask, margins included")
    if unreadable is not None:
        raise unreadable
    roots = {store.name: store.root for store in stores}
    for name, product in check_sets(request, roots, registry=registry):
        print(f"set product absent: {product} of store {name}")


def _listings(paths: Sequence[Path]) -> list[CoverageListing]:
    """Read every listing file, or refuse with each that cannot be read."""
    listings: list[CoverageListing] = []
    problems: list[Problem] = []
    for path in paths:
        try:
            listings.append(CoverageListing.model_validate_json(path.read_bytes()))
        except (OSError, ValueError) as exc:
            problems.append(Problem("coverage", f"the listing cannot be read: {exc}", str(path)))
    if problems:
        raise ConfigurationError(problems)
    return listings


def main(argv: Sequence[str] | None = None) -> int:
    """Resolve, save and print; return the exit status."""
    parser = _Parser(prog="python -m hydro_fetch.query.command", description="Resolve a project into a saved request.")
    parser.add_argument("domain", help="domain of the project in the estate")
    parser.add_argument("project", help="name of the project")
    parser.add_argument("--coverage", nargs="+", type=Path, required=True, metavar="FILE", help="coverage listings")
    parser.add_argument("--output", type=Path, required=True, metavar="FILE", help="where the request is saved")
    parser.add_argument("--estate", metavar="DIR", help="estate, else HYDRO_FETCH_PROJECTS")
    parser.add_argument("--machine", metavar="ID", help="machine id, else HYDRO_FETCH_MACHINE")
    parser.add_argument("--check-stores", action="store_true", help="say what each store can supply")
    args = parser.parse_args(argv)
    registry: Registry | None = None
    stores: tuple[Store, ...] = ()
    try:
        listings = _listings(args.coverage)
        if args.check_stores:
            # The roots of the stores are no part of a request, so the project is kept.
            registry = load_registry()
            loaded = load_project(
                args.domain, args.project, estate=args.estate, machine=args.machine, registry=registry
            )
            request = resolve_request(loaded, listings, registry=registry)
            stores = loaded.stores
        else:
            request = resolve_project(args.domain, args.project, listings, estate=args.estate, machine=args.machine)
        try:
            request.save(args.output)
        except (OSError, ValueError) as exc:
            problem = Problem("output", f"the request cannot be saved: {exc}", str(args.output))
            raise ConfigurationError([problem]) from exc
        print(report(request))
        if registry is not None:
            _check_stores(request, stores, registry)
    except (ConfigurationError, ProcessingError) as error:
        print(error, file=sys.stderr)
        return error.exit_status
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
