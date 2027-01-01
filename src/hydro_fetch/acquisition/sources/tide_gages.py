"""NOAA tide gages through the CO-OPS data API: six-minute and hourly levels and predictions.

One request gives one file, and its name is the request:
``{station}/{product}/{first}-{last}/{datum}/{unit}/{clock}.json``. A request spans a calendar month,
or a calendar year for hourly levels, cut to the days asked for. The recorded requests that touch the
days are sent again first, and only the days they leave over get new ones. A unit is one reply.

The replies are fetched into the folder of the run, where they are what a retrieval records. A
reply that holds no value is removed again.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlencode

from hydro_fetch.acquisition.source import Adapter, Answer, Asked, FoundFile, KeptReply
from hydro_fetch.failures import ConfigurationError, Problem, RetrievalError
from hydro_fetch.markers import replaces

_ADDRESS = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
_NO_DATA = "No data was found"
_WORD = re.compile(r"[A-Za-z0-9_-]+")
"""What a station and a datum may be made of, so that both can stand in a unit name."""


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=step) for step in range((last - first).days + 1)]


def _runs(days: Iterable[date], period: Callable[[date], Any] = lambda day: None) -> list[tuple[date, date]]:
    """Group sorted days into first and last days of runs without a gap that stay in one period."""
    runs: list[tuple[date, date]] = []
    for day in days:
        if runs and (day - runs[-1][1]).days == 1 and period(day) == period(runs[-1][0]):
            runs[-1] = (runs[-1][0], day)
        else:
            runs.append((day, day))
    return runs


def _read(content: bytes, key: str) -> tuple[set[date], set[date]] | None:
    """Return the days of a reply that have a row and those that have a value.

    ``None`` is the statement that there is no data. A reply that is neither raises ``ValueError``.
    """
    document = json.loads(content)
    if isinstance(document, dict):
        error = document.get("error")
        if isinstance(error, dict) and _NO_DATA in str(error.get("message")):
            return None
        rows = document.get(key)
        if isinstance(rows, list) and all(isinstance(row, dict) and "t" in row and "v" in row for row in rows):
            listed, valued = set(), set()
            for row in rows:
                day = date.fromisoformat(str(row["t"])[:10])
                listed.add(day)
                if str(row["v"]).strip():
                    valued.add(day)
            return listed, valued
    raise ValueError(f"the reply is neither data nor a statement of no data: {content[:200]!r}")


def _stored(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


class _TideGage(Adapter):
    product: ClassVar[str]
    """The product of the service."""
    rows: ClassVar[str] = "data"
    """The key of the reply that holds the rows."""
    period: ClassVar[Callable[[date], Any]]
    """The calendar period no request goes beyond."""
    unit: ClassVar[str] = "english"
    clock: ClassVar[str] = "gmt"
    keeps_replies = True

    def __init__(self, source: Any = None, *, repetition: Any = None, sleep: Callable[[float], None] = time.sleep):
        super().__init__(source)
        self._repetition = repetition
        self._sleep = sleep

    def make_source(self) -> Any:
        from hydro_fetch.acquisition.transfer import WebSource

        return WebSource()

    def unit_of(self, file: FoundFile) -> str:
        return f"{self.dataset}-{file.name.removesuffix('.json').replace('/', '-')}"

    @replaces(
        "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:10-74",
        pair_id="tide-station-settings",
    )
    @replaces(
        "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:75-122",
        pair_id="tide-product-reads",
    )
    @replaces(
        "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:123-206",
        pair_id="tide-year-loop",
    )
    def look_up(self, asked: Asked) -> Answer:
        problems = [
            Problem(name, message, value)
            for name, value, message in (
                ("station", asked.station, "a tide gage needs a station of letters, digits, hyphen and underscore"),
                ("datum", asked.datum, "a tide gage needs a vertical datum of letters, digits, hyphen and underscore"),
            )
            if value is None or not _WORD.fullmatch(value)
        ]
        if problems:
            raise ConfigurationError(problems)
        assert asked.replies is not None  # this adapter keeps replies
        try:
            return self._ask(asked, asked.replies)
        except BaseException:
            # Nothing is saved of a failed look-up, so nothing can use its replies.
            shutil.rmtree(asked.replies / self.dataset / str(asked.station), ignore_errors=True)
            raise

    def _recorded_spans(self, asked: Asked) -> list[tuple[date, date]]:
        """The spans of the recorded requests like these that touch the days asked for."""
        spans = []
        wanted = [asked.station, self.product, asked.datum, self.unit, f"{self.clock}.json"]
        for name in sorted(asked.recorded):
            parts = name.split("/")
            if len(parts) != 6 or [*parts[:2], *parts[3:]] != wanted:
                continue
            first, last = (date.fromisoformat(text) for text in parts[2].split("-"))
            if first <= asked.days[-1] and last >= asked.days[0]:
                spans.append((first, last))
        return spans

    def _ask(self, asked: Asked, replies: Path) -> Answer:
        from hydro_fetch.acquisition.transfer import Listed, Repetition, TooLarge, TransferFailed, fetch_files

        repetition = self._repetition or Repetition()
        root = replies.parents[2]
        wanted = set(asked.days)
        files: dict[str, FoundFile] = {}
        sent: dict[str, Any] = {}
        answered: set[date] = set()
        holds: set[date] = set()
        withdrawn: list[str] = []
        failed: list[tuple[str, str]] = []

        def send(first: date, last: date) -> Any:
            """Send one request unless it was sent; return what ``_read`` gave, or False when it failed."""
            name = f"{asked.station}/{self.product}/{first:%Y%m%d}-{last:%Y%m%d}/{asked.datum}/{self.unit}/{self.clock}.json"
            if name in sent:
                return sent[name]
            query = {
                "begin_date": f"{first:%Y%m%d}",
                "end_date": f"{last:%Y%m%d}",
                "station": asked.station,
                "product": self.product,
                "datum": asked.datum,
                "units": self.unit,
                "time_zone": self.clock,
                "format": "json",
                "application": "hydro_fetch",
            }
            address = f"{_ADDRESS}?{urlencode(query)}"
            sent[name] = False
            try:
                (got,) = fetch_files(
                    self.source(),
                    [Listed(f"{self.dataset}/{name}", address, None, None)],
                    replies,
                    repetition=repetition,
                    most_bytes=asked.most_bytes,
                    sleep=self._sleep,
                    clock=asked.clock,
                )
            except TransferFailed as error:
                (lacking,) = error.lacking
                if lacking.error == TooLarge.__name__:
                    raise RetrievalError(
                        f"{self.dataset}: the replies of the run would pass the limit of {asked.most_bytes} bytes; "
                        f"{_stored(replies)} bytes are stored"
                    ) from error
                failed.append((name, lacking.reason))
                return False
            path = Path(got.path)
            try:
                reply = _read(path.read_bytes(), self.rows)
            except ValueError as error:
                path.unlink()
                failed.append((name, str(error)))
                return False
            sent[name] = reply
            span = set(_days(first, last))
            valued = reply[1] & span if reply is not None else set()
            if valued:
                files[name] = FoundFile(
                    name,
                    address,
                    tuple(sorted(valued)),
                    f"station {asked.station}",
                    None,
                    length=got.length,
                    reply=KeptReply(path.relative_to(root).as_posix(), got.length, got.sha256, got.retrieved_at),
                )
            else:
                path.unlink()
                # A list without rows states nothing, so it takes nothing back.
                if name in asked.recorded and (reply is None or reply[0]):
                    withdrawn.append(name)
            return reply

        recorded = self._recorded_spans(asked)
        covered = {day for first, last in recorded for day in _days(first, last)}
        left_over: Sequence[date] = [day for day in asked.days if day not in covered]
        requests = deque([*recorded, *_runs(left_over, self.period)])
        while requests:
            first, last = requests.popleft()
            reply = send(first, last)
            if reply is False:
                continue
            span = [day for day in _days(first, last) if day in wanted]
            if reply is None:
                answered.update(span)
                continue
            listed, valued = reply
            answered.update(valued.intersection(span))
            holds.update(valued.intersection(span))
            left = [day for day in span if day not in valued]
            if first == last:
                if left and first in listed:
                    answered.add(first)
            elif len(left) < len(span):
                requests.extend(_runs(left))
            else:
                requests.extend((day, day) for day in left)

        return Answer(
            files=tuple(files.values()),
            answered=frozenset(answered),
            holds=frozenset(holds),
            withdrawn=tuple(withdrawn),
            failed=tuple(failed),
            facts={"stored_bytes": _stored(replies)},
        )


def _month(day: date) -> tuple[int, int]:
    return day.year, day.month


def _year(day: date) -> int:
    return day.year


class SixMinuteLevel(_TideGage):
    """The verified and preliminary water level, one value every six minutes."""

    dataset = "tide_gage_level_6min"
    product = "water_level"
    period = staticmethod(_month)


class HourlyLevel(_TideGage):
    """The verified hourly height."""

    dataset = "tide_gage_level_1hr"
    product = "hourly_height"
    period = staticmethod(_year)


class SixMinutePrediction(_TideGage):
    """The predicted astronomical tide, one value every six minutes."""

    dataset = "tide_gage_prediction_6min"
    product = "predictions"
    rows = "predictions"
    period = staticmethod(_month)


ADAPTERS = (SixMinuteLevel, HourlyLevel, SixMinutePrediction)
