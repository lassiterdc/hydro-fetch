"""The commands of the acquisition: ``look-up``, ``plan``, ``fetch`` and ``delete``.

Status 1 is a failure of configuration, which includes a raw store the run has not claimed,
status 2 a failure of retrieval and status 3 a stored record that cannot be read. ``fetch`` and
``delete`` need the claim of their run. ``plan`` leaves out the days its derived stores hold.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, NoReturn

from hydro_fetch.acquisition.claim import ClaimError, InvalidNameError
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.plan import make_plan, write_plan
from hydro_fetch.acquisition.records import ChangeListError
from hydro_fetch.acquisition.retrieve import delete_unit, retrieve_unit
from hydro_fetch.acquisition.source import Found, adapter_for
from hydro_fetch.acquisition.store import missing_days
from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError, RetrievalError
from hydro_fetch.query.project import Store
from hydro_fetch.query.request import Request, read_request


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ConfigurationError([Problem("arguments", message, None)])


def _parser() -> _Parser:
    parser = _Parser(prog="python -m hydro_fetch.acquisition.command", description="Ask sources and retrieve files.")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    look = commands.add_parser("look-up", help="ask a source which files it has for some days")
    look.add_argument("dataset")
    look.add_argument("--first", type=date.fromisoformat, required=True)
    look.add_argument("--last", type=date.fromisoformat, required=True)
    look.add_argument("--output", type=Path, required=True, metavar="DIR", help="where the two files are written")
    look.add_argument("--station")
    look.add_argument("--datum")
    look.add_argument("--rectangle", type=float, nargs=4, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    look.add_argument("--most-bytes", type=int, help="limit of the replies a look-up keeps")

    plan = commands.add_parser("plan", help="group the files a request needs into units")
    plan.add_argument("--request", type=Path, required=True, metavar="FILE")
    plan.add_argument("--found", type=Path, nargs="+", required=True, metavar="FILE")
    plan.add_argument("--output", type=Path, required=True, metavar="FILE")
    plan.add_argument(
        "--store",
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "DIR"),
        help="root of a derived store of the request; each one is needed",
    )

    fetch = commands.add_parser("fetch", help="retrieve the units of a plan")
    fetch.add_argument("--keep", action="store_true", help="keep the raw files after the run")
    fetch.add_argument("--job", default=f"pid-{os.getpid()}")
    fetch.add_argument("--simultaneous", type=int, default=1, help="transfers at once")
    delete = commands.add_parser("delete", help="delete the raw files of units")

    for command in (look, fetch, delete):
        command.add_argument("--root", type=Path, required=True, metavar="DIR", help="root of the raw store")
        command.add_argument("--run", required=True)
    for command in (look, fetch):
        command.add_argument("--accept", action="append", default=[], metavar="DIGEST", help="accepted change list")
    for command in (fetch, delete):
        command.add_argument("--plan", type=Path, required=True, metavar="FILE")
        command.add_argument("--unit", action="append", metavar="NAME", help="else every unit of the plan")
    return parser


def _units(path: Path, names: Sequence[str] | None) -> list[dict[str, Any]]:
    try:
        plan = json.loads(path.read_bytes())
        units = {unit["unit"]: unit for unit in plan["units"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ConfigurationError([Problem("plan", f"the plan cannot be read: {error}", str(path))]) from error
    unknown = sorted(set(names or ()) - set(units))
    if unknown:
        raise ConfigurationError([Problem("unit", "the plan holds no such unit", unknown)])
    return [units[name] for name in names] if names else list(units.values())


def _look_up(args: argparse.Namespace) -> int:
    listing, found = look_up(
        adapter_for(args.dataset),
        args.first,
        args.last,
        root=args.root,
        run=args.run,
        folder=args.output,
        now=datetime.now(UTC),
        station=args.station,
        datum=args.datum,
        rectangle=tuple(args.rectangle) if args.rectangle else None,
        accepted=args.accept,
        most_bytes=args.most_bytes,
    )
    for day, state in sorted(listing.days.items()):
        print(f"{day} {state.value}")
    print(f"{len(found.files)} file(s)")
    for call, reason in found.failed:
        print(f"{call}: {reason}", file=sys.stderr)
    return RetrievalError.exit_status if found.failed else 0


def _derived_stores(request: Request, given: Sequence[Sequence[str]]) -> list[Store]:
    """Return the derived stores of the request with their roots, or refuse."""
    wanted = {name for name, kind in request.document["handling"]["stores"].items() if kind == "derived"}
    roots = {name: Path(root) for name, root in given}
    problems = [Problem("store", "the request has no such derived store", name) for name in sorted(set(roots) - wanted)]
    problems += [
        Problem("store", "no root is given for the derived store", name) for name in sorted(wanted - set(roots))
    ]
    problems += [
        Problem("store", "the root is not a folder", str(root)) for root in roots.values() if not root.is_dir()
    ]
    if problems:
        raise ConfigurationError(problems)
    return [Store(name, "derived", root) for name, root in sorted(roots.items())]


def _plan(args: argparse.Namespace) -> int:
    request = read_request(args.request)
    found = []
    for path in args.found:
        try:
            found.append(Found.from_bytes(path.read_bytes()))
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ConfigurationError([Problem("found", f"the file cannot be read: {error}", str(path))]) from error
    stores = _derived_stores(request, args.store)
    days = {}
    for label, entry in request.document["products"]["entries"].items():
        # A day the readers of an entry ask beyond its own days is planned through those readers.
        _, lacking = missing_days(request, label, stores)
        days[label] = [date.fromisoformat(text) for text in entry["days"]["published"] if text in lacking]
    plan = make_plan(request, found, days)
    try:
        write_plan(plan, args.output)
    except OSError as error:
        raise ConfigurationError([Problem("output", f"the plan cannot be saved: {error}", str(args.output))]) from error
    for unit in plan["units"]:
        print(f"{unit['unit']}: {len(unit['files'])} file(s), at most {unit['most_bytes']} bytes")
    return 0


def _fetch(args: argparse.Namespace) -> int:
    status = 0
    for unit in _units(args.plan, args.unit):
        try:
            record = retrieve_unit(
                adapter_for(unit["dataset"]),
                unit,
                root=args.root,
                run=args.run,
                job=args.job,
                keep=args.keep,
                accepted=args.accept,
                simultaneous=args.simultaneous,
            )
        except RetrievalError as error:
            if error.halts:
                raise
            print(f"{unit['unit']}: {error}", file=sys.stderr)
            status = error.exit_status
            continue
        print(f"{unit['unit']}: {len(record.files)} file(s) recorded")
    return status


def _delete(args: argparse.Namespace) -> int:
    for unit in _units(args.plan, args.unit):
        delete_unit(unit, root=args.root, run=args.run)
        print(f"{unit['unit']}: deleted")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return the exit status."""
    acts = {"look-up": _look_up, "plan": _plan, "fetch": _fetch, "delete": _delete}
    try:
        args = _parser().parse_args(argv)
        return acts[args.command](args)
    except (ConfigurationError, RetrievalError, ProcessingError) as error:
        print(error, file=sys.stderr)
        return error.exit_status
    except (ClaimError, InvalidNameError, ChangeListError) as error:
        print(error, file=sys.stderr)
        return ConfigurationError.exit_status


if __name__ == "__main__":
    raise SystemExit(main())
