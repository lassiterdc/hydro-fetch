"""The days of a verdict: marks, steps that read ahead, window dependence, months and pieces."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hydro_fetch.query.span import DayState
from hydro_fetch.query.verdict import judge

from .test_request import step
from .test_verdict import (
    ELSEWHERE,
    data,
    failing,
    files_listing,
    registry,  # noqa: F401
    resolved,
    store,
)

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def days(*numbers: int) -> tuple[str, ...]:
    return tuple(f"2024-06-{number:02}" for number in numbers)


def written(tmp_path: Path, registry, asked: dict, files) -> Path:  # noqa: F811
    request = resolved(tmp_path / "w", registry, asked, files)
    store(tmp_path / "store", request, files)
    return tmp_path / "store"


def test_a_changed_mark_rules_out_its_day_only(tmp_path: Path, registry):  # noqa: F811
    root = written(tmp_path, registry, data(), files_listing())
    now = files_listing(marks={date(2024, 6, 12): "v2"})
    verdict = judge(resolved(tmp_path / "r", registry, data(), now), "rain", root, registry=registry)

    assert set(verdict.held) == set(days(10, 11, 13, 14))
    assert verdict.missing == days(12) and verdict.pieces == (days(12),)
    assert verdict.reasons["2024-06-12"] == "the stored product differs in source_files"


def test_a_step_that_reads_a_day_ahead_ties_a_file_to_two_days(tmp_path: Path, registry):  # noqa: F811
    asked = data(steps=[step("ahead")])
    root = written(tmp_path, registry, asked, files_listing())
    now = files_listing(marks={date(2024, 6, 12): "v2"})
    verdict = judge(resolved(tmp_path / "r", registry, asked, now), "rain", root, registry=registry)

    assert verdict.missing == days(11, 12)
    assert verdict.pieces == (days(11, 12),)


def test_a_file_that_is_not_needed_makes_no_difference(tmp_path: Path, registry):  # noqa: F811
    root = written(tmp_path, registry, data(), files_listing())
    outside = files_listing(marks={date(2024, 6, 20): "v2"})
    verdict = judge(resolved(tmp_path / "r", registry, data(), outside), "rain", root, registry=registry)
    assert not verdict.missing

    away = files_listing(area=ELSEWHERE, marks={date(2024, 6, 12): "v2"})
    verdict = judge(resolved(tmp_path / "e", registry, data(), away), "rain", root, registry=registry)
    assert not failing(verdict) and len(verdict.held) == 5


def test_a_needed_file_that_left_the_listing_or_lost_its_mark_is_no_match(tmp_path: Path, registry):  # noqa: F811
    root = written(tmp_path, registry, data(), files_listing())
    files = files_listing()
    gone = files.model_copy(update={"files": [f for f in files.files if f.name != "2024-06-12.nc"]})
    unmarked = files_listing(marks={date(2024, 6, 12): None})
    for name, now in (("gone", gone), ("unmarked", unmarked)):
        verdict = judge(resolved(tmp_path / name, registry, data(), now), "rain", root, registry=registry)
        assert verdict.missing == days(12)


def test_values_that_depend_on_the_window_are_not_used_once_a_day_appears(tmp_path: Path, registry):  # noqa: F811
    asked = data("2024-06-01", "2024-06-05", steps=[step("wholly")])
    gap = files_listing(states={date(2024, 6, 3): DayState.not_published})
    root = written(tmp_path, registry, asked, gap)

    same = judge(resolved(tmp_path / "s", registry, asked, gap), "rain", root, registry=registry)
    assert set(same.held) == set(days(1, 2, 4, 5)) and same.not_published == days(3)

    now = judge(resolved(tmp_path / "n", registry, asked, files_listing()), "rain", root, registry=registry)
    assert now.held == {} and now.missing == days(1, 2, 3, 4, 5)
    assert now.pieces == (days(1, 2, 3, 4, 5),)


def test_a_dependent_store_of_two_days_serves_no_part_of_three(tmp_path: Path, registry):  # noqa: F811
    root = written(tmp_path, registry, data("2024-06-01", "2024-06-02", steps=[step("wholly")]), files_listing())
    asked = data("2024-06-01", "2024-06-03", steps=[step("wholly")])
    verdict = judge(resolved(tmp_path / "r", registry, asked, files_listing()), "rain", root, registry=registry)
    assert verdict.held == {} and verdict.pieces == (days(1, 2, 3),)

    shorter = data("2024-06-01", "2024-06-01", steps=[step("wholly")])
    verdict = judge(resolved(tmp_path / "q", registry, shorter, files_listing()), "rain", root, registry=registry)
    assert verdict.held == {}


def test_days_held_missing_and_not_published(tmp_path: Path, registry):  # noqa: F811
    absent = files_listing(states={date(2024, 6, 4): DayState.not_published})
    asked = data("2024-06-01", "2024-06-04")
    root = written(tmp_path, registry, data("2024-06-01", "2024-06-02"), absent)
    request = resolved(tmp_path / "r", registry, asked, absent)

    verdict = judge(request, "rain", root, registry=registry)
    assert set(verdict.held) == set(days(1, 2))
    assert verdict.missing == days(3) and verdict.not_published == days(4)
    assert verdict.pieces == (days(3),)
    assert verdict.reasons["2024-06-04"] == "not published"

    third = resolved(tmp_path / "x", registry, data("2024-06-03", "2024-06-03"), absent)
    store(tmp_path / "store", third, absent, name="third")
    verdict = judge(request, "rain", root, registry=registry)
    assert set(verdict.held) == set(days(1, 2, 3)) and verdict.pieces == ()


def month(first: str, last: str) -> dict:
    return data(first, last, timestep="P1M", steps=[step("monthly")])


def test_a_month_serves_a_day_of_it_and_a_day_does_not_serve_another(tmp_path: Path, registry):  # noqa: F811
    files = files_listing()
    whole = resolved(tmp_path / "w", registry, month("2024-07-01", "2024-07-31"), files)
    store(tmp_path / "month", whole, files)
    fifteenth = resolved(tmp_path / "f", registry, month("2024-07-15", "2024-07-15"), files)
    store(tmp_path / "day", fifteenth, files)

    served = judge(fifteenth, "rain", tmp_path / "month", registry=registry)
    assert len(served.held) == 31
    assert judge(fifteenth, "rain", tmp_path / "day", registry=registry).held
    sixteenth = resolved(tmp_path / "s", registry, month("2024-07-16", "2024-07-16"), files)
    assert judge(sixteenth, "rain", tmp_path / "month", registry=registry).held
    assert judge(sixteenth, "rain", tmp_path / "day", registry=registry).held == {}


def test_a_month_is_one_piece_with_all_its_days(tmp_path: Path, registry):  # noqa: F811
    request = resolved(tmp_path / "p", registry, month("2024-06-15", "2024-07-15"), files_listing())
    verdict = judge(request, "rain", tmp_path / "none", registry=registry)
    assert [len(piece) for piece in verdict.pieces] == [30, 31]
