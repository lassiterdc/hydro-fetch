"""The coverage listing and the sorting of a span into day states."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hydro_fetch.query import span
from hydro_fetch.query.span import CoverageListing, DayState, days_of

JUNE = date(2024, 6, 1)
JUNE_2 = date(2024, 6, 2)
JUNE_3 = date(2024, 6, 3)
MAY_31 = date(2024, 5, 31)
LOOKED_UP_AT = datetime(2024, 6, 3, 12, 0, tzinfo=UTC)


def _listing(first: date, last: date, states: Mapping[date, DayState | str], **extra: Any) -> CoverageListing:
    payload: dict[str, Any] = {
        "dataset": "mrms_2min",
        "first": first,
        "last": last,
        "looked_up_at": LOOKED_UP_AT,
        "days": states,
        **extra,
    }
    return CoverageListing.model_validate(payload)


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dataset": "mrms_2min",
        "station": None,
        "first": JUNE,
        "last": JUNE,
        "looked_up_at": LOOKED_UP_AT,
        "days": {JUNE: "published"},
        "files": [],
    }
    payload.update(overrides)
    return payload


def test_one_listing_leaves_the_second_day_unknown_and_the_other_calls_it_not_published():
    looked_up_first_only = _listing(JUNE, JUNE, {JUNE: DayState.published})
    assert days_of(looked_up_first_only, JUNE, JUNE_2) == ([JUNE], [], [JUNE_2])

    looked_up_both = _listing(JUNE, JUNE_2, {JUNE: DayState.published, JUNE_2: DayState.not_published})
    assert days_of(looked_up_both, JUNE, JUNE_2) == ([JUNE], [JUNE_2], [])


def test_an_unanswered_day_inside_a_run_is_unknown():
    listing = _listing(
        JUNE,
        JUNE_3,
        {JUNE: DayState.published, JUNE_2: DayState.unanswered, JUNE_3: DayState.not_published},
    )
    assert days_of(listing, JUNE, JUNE_3) == ([JUNE], [JUNE_3], [JUNE_2])


@pytest.mark.parametrize(
    ("states", "missing"),
    [
        ({JUNE_2: "published", JUNE_3: "published"}, "2024-06-01"),
        ({JUNE: "published", JUNE_3: "published"}, "2024-06-02"),
        ({JUNE: "published", JUNE_2: "published"}, "2024-06-03"),
    ],
)
def test_a_listing_that_lost_a_day_of_its_run_is_refused_with_the_day_named(states: Mapping[date, str], missing: str):
    with pytest.raises(ValidationError) as caught:
        _listing(JUNE, JUNE_3, states)
    assert missing in str(caught.value)


@pytest.mark.parametrize(
    ("states", "outside"),
    [
        ({JUNE: "published", JUNE_2: "published"}, "2024-06-02"),
        ({MAY_31: "published", JUNE: "published"}, "2024-05-31"),
    ],
)
def test_a_listing_with_a_day_outside_its_run_is_refused_with_the_day_named(states: Mapping[date, str], outside: str):
    with pytest.raises(ValidationError) as caught:
        _listing(JUNE, JUNE, states)
    assert outside in str(caught.value)


def test_a_shorter_look_up_with_its_own_bounds_is_accepted():
    two_days = _listing(JUNE, JUNE_2, {JUNE: "published", JUNE_2: "unanswered"})
    assert sorted(two_days.days) == [JUNE, JUNE_2]

    one_day = _listing(JUNE_3, JUNE_3, {JUNE_3: "not_published"})
    assert one_day.first == one_day.last == JUNE_3
    assert days_of(one_day, JUNE, JUNE_3) == ([], [JUNE_3], [JUNE, JUNE_2])


def test_looked_up_at_is_always_given_by_the_caller_with_its_time_zone():
    without = _payload()
    del without["looked_up_at"]
    with pytest.raises(ValidationError):
        CoverageListing.model_validate(without)

    naive = datetime(2024, 6, 3, 12, 0)
    with pytest.raises(ValidationError):
        CoverageListing.model_validate(_payload(looked_up_at=naive))

    assert CoverageListing.model_validate(_payload()).looked_up_at == LOOKED_UP_AT


def test_a_file_states_its_name_days_area_and_mark():
    marked = CoverageListing.model_validate(
        _payload(files=[{"name": "MRMS_20240601.grib2", "days": [JUNE], "area": {"x": [0.0, 1.0]}, "mark": "etag-1"}])
    )
    assert marked.files[0].name == "MRMS_20240601.grib2"
    assert marked.files[0].days == [JUNE]
    assert marked.files[0].area == {"x": [0.0, 1.0]}
    assert marked.files[0].mark == "etag-1"

    unmarked = CoverageListing.model_validate(
        _payload(files=[{"name": "MRMS_20240601.grib2", "days": [JUNE], "area": None}])
    )
    assert unmarked.files[0].mark is None


_CLOCK_METHODS = frozenset({"now", "today", "utcnow", "utcfromtimestamp"})
_CLOCK_TIME_FUNCTIONS = frozenset(
    {
        "time",
        "time_ns",
        "monotonic",
        "monotonic_ns",
        "perf_counter",
        "perf_counter_ns",
        "process_time",
        "process_time_ns",
        "localtime",
        "gmtime",
        "ctime",
        "clock_gettime",
        "strftime",
    }
)


def _clock_reads(package: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        time_modules = {"time"}
        time_functions: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "time":
                        time_modules.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module == "time":
                for alias in node.names:
                    if alias.name in _CLOCK_TIME_FUNCTIONS:
                        time_functions.add(alias.asname or alias.name)
        hits: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                if node.attr in _CLOCK_METHODS:
                    hits.append(node.attr)
                elif (
                    node.attr in _CLOCK_TIME_FUNCTIONS
                    and isinstance(node.value, ast.Name)
                    and node.value.id in time_modules
                ):
                    hits.append(f"{node.value.id}.{node.attr}")
            elif isinstance(node, ast.Name) and node.id in time_functions:
                hits.append(node.id)
        if hits:
            found[str(path.relative_to(package))] = hits
    return found


def test_the_clock_scan_fails_on_a_call_that_reads_the_clock(tmp_path: Path):
    (tmp_path / "clocky.py").write_text(
        "import datetime\nimport time\n\n\ndef stamps():\n    return datetime.datetime.now(), time.time()\n",
        encoding="utf-8",
    )
    assert _clock_reads(tmp_path) == {"clocky.py": ["now", "time.time"]}


def test_nothing_in_the_query_package_reads_the_clock():
    assert _clock_reads(Path(span.__file__).parent) == {}
