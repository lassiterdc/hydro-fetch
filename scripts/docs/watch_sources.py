#!/usr/bin/env python3
"""Look at the real sources, and run the pages with them.

    watch_sources.py
    watch_sources.py pages --files DIR [--version V]

Without a command each supported dataset is asked for its newest day with data, the newest file is
fetched into a temporary folder and its form is compared with what is expected of it. `pages` runs
the steps of the pages with the wheel of `--files` and the real sources.

An outage is a passing fault that outlasted the repetitions. It is warned of and passes. Everything
else that fails is a broken form or a broken example.

Status 0 means that nothing is broken, 1 that something is.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numcodecs
import numpy as np
from rasterio.io import MemoryFile

from hydro_fetch.acquisition.source import Adapter, Answer, Asked, FoundFile, adapter_for
from hydro_fetch.acquisition.transfer import Listed, Repetition, _PassingFault, fetch_files
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import load_registry

# The gage the tide datasets are asked for, and the datum of its levels.
STATION = "8638610"
DATUM = "MLLW"
# How many days back a gage is asked. Verified hourly heights are published months at a time.
TIDE_DAYS = {"tide_gage_level_6min": 7, "tide_gage_level_1hr": 92, "tide_gage_prediction_6min": 7}
# How many days back a source with one file or more for each day is asked.
DAYS_BACK = 7
_NAMED_TIME = re.compile(r"_(\d{8}-\d{6})\.grib2\.gz$")


@dataclass(frozen=True)
class Look:
    """What was found of one dataset or stored file: `sound`, `outage` or `broken`."""

    name: str
    state: str
    detail: str


class LookError(Exception):
    """Why a look did not find the newest file in order."""

    def __init__(self, *reasons: str) -> None:
        self.reasons = reasons
        super().__init__("; ".join(reasons))


class Noting:
    """A source that notes each passing fault, because the answer of a look-up keeps only its text."""

    def __init__(self, source: Any) -> None:
        self._source = source
        self.passing: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._source, name)

    def _note(self, action: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return action(*args, **kwargs)
        except _PassingFault as fault:
            self.passing.append(str(fault))
            raise

    def list(self, *args: Any, **kwargs: Any) -> Iterator[Any]:
        try:
            yield from self._source.list(*args, **kwargs)
        except _PassingFault as fault:
            self.passing.append(str(fault))
            raise

    def head(self, *args: Any, **kwargs: Any) -> Any:
        return self._note(self._source.head, *args, **kwargs)

    def _attempt(self, *args: Any, **kwargs: Any) -> Any:
        return self._note(self._source._attempt, *args, **kwargs)

    def state_of(self, reasons: Sequence[str]) -> str:
        """`outage` when every reason tells of a noted passing fault, else `broken`."""
        passing = all(any(fault in reason for fault in self.passing) for reason in reasons)
        return "outage" if reasons and passing else "broken"


def _now() -> datetime:
    return datetime.now(UTC)


def fetch(source: Any, file: FoundFile | Listed, folder: Path) -> Path:
    """Fetch one file of a source into `folder`."""
    listed = Listed(file.name, file.address, file.mark, file.length)
    (got,) = fetch_files(source, [listed], folder, repetition=Repetition(), sleep=time.sleep, clock=_now)
    return Path(got.path)


def grib_form(content: bytes, name: str, grid: Grid) -> None:
    """Refuse a file that is not one gzipped GRIB2 message on `grid` for the time in its name."""
    try:
        data = gzip.decompress(content)
    except Exception as error:
        raise LookError(f"{name}: does not unpack as gzip: {error}") from error
    if data[:4] != b"GRIB" or data[7:8] != b"\x02" or int.from_bytes(data[8:16]) != len(data):
        raise LookError(f"{name}: is not one GRIB2 message")
    try:
        with MemoryFile(data, ext=".grib2") as memory, memory.open() as opened:
            shape = (opened.width, opened.height)
            edges = tuple(opened.bounds)
            valid = int(opened.tags(1)["GRIB_VALID_TIME"].split()[0])
    except Exception as error:
        raise LookError(f"{name}: the GRIB2 message cannot be read: {error}") from error
    if shape != (grid.nx, grid.ny):
        raise LookError(f"{name}: the grid has {shape[0]} by {shape[1]} cells, not {grid.nx} by {grid.ny}")
    expected = (grid.x[0], grid.y[0], grid.x[1], grid.y[1])
    if not all(math.isclose(found, wanted, abs_tol=1e-4) for found, wanted in zip(edges, expected, strict=True)):
        raise LookError(f"{name}: the edges of the grid are {edges}, not {expected}")
    named = _NAMED_TIME.search(name)
    if named is None:
        raise LookError(f"{name}: the name states no time")
    stated = datetime.strptime(named[1], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
    if valid != stated.timestamp():
        raise LookError(f"{name}: the message is for {datetime.fromtimestamp(valid, UTC)}, not {stated}")


def _look_up(adapter: Adapter, days: Sequence[date], replies: Path | None = None) -> Answer:
    gage = adapter.keeps_replies
    answer = adapter.look_up(
        Asked(
            days=tuple(days),
            station=STATION if gage else None,
            datum=DATUM if gage else None,
            rectangle=None,
            recorded={},
            replies=replies,
            most_bytes=None,
            clock=_now,
        )
    )
    if answer.failed:
        raise LookError(*(reason for _, reason in answer.failed))
    return answer


def _gage(adapter: Adapter, folder: Path, today: date) -> str:
    """The replies of a gage are read by the look-up itself, as the adapter reads them."""
    replies = folder / "runs" / "watch" / "replies"
    replies.mkdir(parents=True)
    back = TIDE_DAYS.get(adapter.dataset, DAYS_BACK)
    answer = _look_up(adapter, [today - timedelta(days=step) for step in reversed(range(back))], replies)
    if not answer.holds:
        raise LookError(f"station {STATION} has no day with data in the last {back} days")
    return f"data up to {max(answer.holds)}"


def _aorc(adapter: Adapter, folder: Path, today: date) -> str:
    """The description of the newest store gives its newest day; one part of it is fetched."""
    for year in (today.year, today.year - 1, today.year - 2):
        facts = _look_up(adapter, [date(year, 12, 31)]).facts["years"].get(str(year))
        if facts:
            break
    else:
        raise LookError("there is no store of the last three years")
    end = datetime.fromisoformat(facts["first_hour"]) + timedelta(hours=facts["hours"])
    newest = (end - timedelta(days=1)).date()
    answer = _look_up(adapter, [newest])
    parts = [item for item in answer.files if not adapter.unit_of(item).endswith("-grid")]
    if newest not in answer.holds or not parts:
        raise LookError(f"{newest}: the store does not give the parts of its newest day")
    last = max(adapter.unit_of(item) for item in parts)
    part = min((item for item in parts if adapter.unit_of(item) == last), key=lambda item: item.name)
    described = next(item for item in answer.files if item.name == f"{newest.year}.zarr/.zmetadata")
    array = json.loads(fetch(adapter.source(), described, folder).read_bytes())["metadata"]["APCP_surface/.zarray"]
    content: Any = fetch(adapter.source(), part, folder).read_bytes()
    for codec in [array["compressor"], *reversed(array.get("filters") or [])]:
        if codec:
            content = numcodecs.get_codec(codec).decode(content)
    found, stated = memoryview(content).nbytes, math.prod(array["chunks"]) * np.dtype(array["dtype"]).itemsize
    if found != stated:
        raise LookError(f"{part.name}: the part holds {found} bytes, and its description states {stated}")
    return f"data up to {newest}"


def _daily(adapter: Adapter, folder: Path, today: date) -> str:
    """A source whose files are listed for each day: walk back to the newest day that has one."""
    start = min(today, adapter.last_day or today)
    for back in range(DAYS_BACK):
        files = _look_up(adapter, [start - timedelta(days=back)]).files
        if files:
            break
    else:
        raise LookError(f"no file in the {DAYS_BACK} days up to {start}")
    newest = max(files, key=lambda item: item.name)
    if not newest.name.endswith(".grib2.gz"):
        # The yearly archive of the reanalysis is too large to fetch each hour.
        return f"{newest.name} is listed; it is not fetched"
    grid = load_registry().datasets[adapter.dataset].grid
    assert grid is not None  # the registry states a grid for each dataset of GRIB files
    grib_form(fetch(adapter.source(), newest, folder).read_bytes(), newest.name, grid)
    return f"{newest.name} has the expected form"


def look(dataset: str, source: Any = None, *, today: date | None = None) -> Look:
    """Look at one dataset; `source` stands in for its own."""
    noting = Noting(source if source is not None else adapter_for(dataset).make_source())
    adapter = adapter_for(dataset, source=noting)
    newest = _gage if adapter.keeps_replies else _aorc if dataset == "aorc" else _daily
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-watch-") as folder:
        try:
            return Look(dataset, "sound", newest(adapter, Path(folder), today or _now().date()))
        except LookError as error:
            return Look(dataset, noting.state_of(error.reasons), str(error))
        except Exception as error:  # one dataset that fails does not hide the others
            return Look(dataset, noting.state_of([str(error)]), f"{type(error).__name__}: {error}")


def supported() -> list[str]:
    return [name for name, dataset in load_registry().datasets.items() if dataset.state == "supported"]


def report(looks: Sequence[Look]) -> int:
    """Print each look, with the marks GitHub shows for a warning and an error; return the status."""
    on_github = os.environ.get("GITHUB_ACTIONS") == "true"
    for item in looks:
        line = f"{item.name}: {item.state}: {item.detail}"
        mark = {"outage": "::warning::", "broken": "::error::"}.get(item.state, "") if on_github else ""
        print(mark + (line.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A") if mark else line))
    return 1 if any(item.state == "broken" for item in looks) else 0


def run_real(files: Path, version: str | None) -> int:
    """Run the steps of the pages with the real sources; a failure is judged by a look at them."""
    import build  # the libraries of the site, which a look does not need

    docs = build.ROOT / "docs"
    try:
        with tempfile.TemporaryDirectory(prefix="hydro-fetch-real-") as scratch:
            choice = build.choose(build.ROOT, build.read_pages(docs), version)
            copy = Path(scratch) / "pages"
            build.write_copy(docs, copy, choice)
            build.run_steps(copy, choice.pages, root=build.ROOT, wheel=build.find_wheel(files), stored=None)
    except build.BuildError as reason:
        print(reason)
        looks = [look(dataset) for dataset in supported()]
        report(looks)
        states = {item.state for item in looks}
        # A page is called an outage only when the look finds one and nothing broken.
        state = "outage" if "outage" in states and "broken" not in states else "broken"
        return report([Look("pages", state, str(reason))])
    print("the pages ran with the real sources")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    commands = parser.add_subparsers(dest="command")
    pages = commands.add_parser("pages", help="run the steps of the pages with the real sources")
    pages.add_argument("--files", type=Path, required=True, metavar="DIR", help="the folder of the wheel")
    pages.add_argument("--version", help="the release whose pages are run")
    args = parser.parse_args(argv)
    if args.command == "pages":
        return run_real(args.files, args.version)
    return report([look(dataset) for dataset in supported()])


if __name__ == "__main__":
    sys.exit(main())
