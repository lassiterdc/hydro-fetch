"""The command of the normalization: make the products of one entry from its retrieved files.

It makes one product after the other and goes on after a refused one. It exits with 0 when none was
refused, and otherwise with the first of configuration (1), retrieval (2) and processing (3).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import NoReturn

from hydro_fetch import __version__
from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError, RetrievalError
from hydro_fetch.normalization.normalize import inputs_for, normalize
from hydro_fetch.product.emit import RunContext
from hydro_fetch.query.request import read_request

_SUFFIXES = {"zarr": "zarr", "netcdf": "nc"}
_STORE = "raw"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ConfigurationError([Problem("arguments", message, None)])


def _count(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f"{text} is not a number of at least 1")
    return number


def _parser() -> _Parser:
    parser = _Parser(
        prog="python -m hydro_fetch.normalization.command", description="Make products from retrieved files."
    )
    parser.add_argument("--request", type=Path, required=True, metavar="FILE")
    parser.add_argument("--label", required=True, help="the entry of the request")
    parser.add_argument("--plan", type=Path, required=True, metavar="FILE")
    parser.add_argument("--root", type=Path, required=True, metavar="DIR", help="root of the raw store")
    parser.add_argument("--output", type=Path, required=True, metavar="DIR")
    parser.add_argument("--format", choices=sorted(_SUFFIXES), required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--first", type=date.fromisoformat, help="else the first published day of the entry")
    parser.add_argument("--last", type=date.fromisoformat, help="else the last published day of the entry")
    parser.add_argument("--days", type=_count, default=1, help="days in one product")
    parser.add_argument("--replace", action="store_true", help="make a product that differs again")
    parser.add_argument("--cores", type=_count, default=4)
    return parser


def _products(published: Sequence[date], first: date, last: date, length: int) -> Iterator[list[date]]:
    """Yield the days of each product from first to last that holds a published day."""
    day = first
    while day <= last:
        days = [day + timedelta(days=offset) for offset in range(min(length, (last - day).days + 1))]
        if set(days).intersection(published):
            yield days
        day += timedelta(days=length)


def _make(args: argparse.Namespace) -> int:
    request = read_request(args.request)
    entry = request.document["products"]["entries"].get(args.label)
    if entry is None:
        raise ConfigurationError([Problem("label", "the request has no such entry", args.label)])
    try:
        plan = json.loads(args.plan.read_bytes())
        plan["units"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ConfigurationError([Problem("plan", f"the plan cannot be read: {error}", str(args.plan))]) from error
    published = [date.fromisoformat(text) for text in entry["days"]["published"]]
    first, last = args.first or min(published), args.last or max(published)
    context = RunContext(
        f"hydro-fetch {__version__}",
        request.products_digest,
        {"run_id": args.run, "run_start": datetime.now(UTC).isoformat(timespec="seconds")},
    )

    products = list(_products(published, first, last, args.days))
    if not products:
        raise ConfigurationError(
            [
                Problem(
                    "arguments",
                    "no published day of the entry lies from --first to --last",
                    f"{first.isoformat()} to {last.isoformat()}",
                )
            ]
        )
    refused: list[tuple[str, int]] = []
    for days in products:
        name = f"{days[0]:%Y%m%d}" if len(days) == 1 else f"{days[0]:%Y%m%d}-{days[-1]:%Y%m%d}"
        target = args.output / args.label / f"{name}.{_SUFFIXES[args.format]}"
        try:
            source = inputs_for(request, args.label, days, plan=plan, root=args.root, store=_STORE)
            made = normalize(
                request,
                args.label,
                days,
                target,
                source=source,
                stores={_STORE: args.root},
                format=args.format,
                run_context=context,
                replace=args.replace,
                cores=args.cores,
            )
        except Exception as error:  # every refusal is reported, and the next product is made
            line = f"{target}: refused: {error}"
            refused.append((line, getattr(error, "exit_status", ProcessingError.exit_status)))
            print(line, flush=True)
            continue
        print(f"{target}: {'made' if made.state == 'made' else 'already made'}", flush=True)

    if not refused:
        return 0
    print(f"{len(refused)} refused:", file=sys.stderr)
    for line, _ in refused:
        print(line, file=sys.stderr)
    return min(status for _, status in refused)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return the exit status."""
    try:
        return _make(_parser().parse_args(argv))
    except (ConfigurationError, RetrievalError, ProcessingError) as error:
        print(error, file=sys.stderr)
        return error.exit_status


if __name__ == "__main__":
    raise SystemExit(main())
