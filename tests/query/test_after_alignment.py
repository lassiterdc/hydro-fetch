"""What a product is after the alignment: the table of pairs, from facts and from finished products."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest

from hydro_fetch.product import options
from hydro_fetch.query.results import Facts
from tests.query.test_results import REGISTRY_FILE, UNITS, aligned, check, facts, finished, messages


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    monkeypatch.setattr(options, "REGISTRY_PATH", REGISTRY_FILE)


# The first product, the second one that gives the time step, the reducer, and either the
# kind and unit of both after the alignment or a part of the refusal.
NOON = ("level", "P1D", "2026-01-01T12:00")
PAIRS = {
    "same-days": (("level", "P1D"), ("level", "P1D"), "mean", ("level", "m", False)),
    "level-held": (("level", "P1D"), ("level", "PT1H"), "mean", "held"),
    "hours-to-days": (("level", "PT1H"), ("level", "P1D"), "mean", ("level", "m", True)),
    "days-from-noon": (NOON, ("level", "P1D"), "mean", ("level", "m", True)),
    "rate-summed": (("rate", "PT1H"), ("amount", "P1D"), "sum", ("amount", "mm", True)),
    "rate-beside-amount": (("rate", "PT1H"), ("amount", "P1D"), "mean", "kind"),
    "amount-beside-rate": (("amount", "PT1H"), ("rate", "P1D"), "sum", "kind"),
    "amounts-averaged": (("amount", "PT1H"), ("rate", "P1D"), "mean", ("rate", "mm/h", True)),
    "rate-stays-by-sum": (("rate", "P1D"), ("amount", "PT1H"), "sum", "kind"),
    "rate-stays-by-mean": (("rate", "P1D"), ("amount", "PT1H"), "mean", "kind"),
    "two-kinds": (("rate", "PT3M"), ("amount", "PT2M"), "sum", "two kinds, rate and amount"),
}


def direct(name: str, kind: str, step: str, start: str = "2026-01-01T00:00", **changes: Any) -> Facts:
    return facts(name, kind, step, first=datetime.fromisoformat(start), **changes)


def from_files(tmp_path, name: str, kind: str, step: str, start: str = "2026-01-01T00:00", **changes: Any) -> Facts:
    return finished(tmp_path / f"{name}.nc", kind, step=step, span=(f"{start}Z", "2026-01-31T12:00Z"), **changes)


@pytest.mark.parametrize("source", ["facts", "files"])
@pytest.mark.parametrize("row", PAIRS)
def test_each_pair_of_the_table_gets_its_answer(tmp_path, source, row):
    first_of, second_of, reducer, expected = PAIRS[row]
    if source == "facts":
        first, second = direct("first_one", *first_of), direct("second_one", *second_of)
    else:
        first, second = from_files(tmp_path, "first_one", *first_of), from_files(tmp_path, "second_one", *second_of)

    answer = check({"first": first, "second": second}, alignment=aligned(second, reducer))

    if isinstance(expected, str):
        assert expected in messages(answer)
        return
    assert not answer.problems
    kind, unit, reduced = expected
    after_first, after_second = answer.products["first"][0], answer.products["second"][0]
    assert (after_first.kind, after_first.unit, after_first.reduced) == (kind, unit, reduced)
    assert (after_second.kind, after_second.unit, after_second.reduced) == (kind, unit, False)
    assert after_first.timestep == second.timestep


def test_two_kinds_of_one_product_are_named(tmp_path):
    first = from_files(tmp_path, "first_one", "rate", "PT3M")
    second = from_files(tmp_path, "second_one", "amount", "PT2M")

    answer = check({"first": first, "second": second}, alignment=aligned(second, "sum"))

    assert "first_one" in messages(answer)


@pytest.mark.parametrize("positions", [("interval_start", "interval_end"), ("interval_end", "interval_start")])
def test_equal_bounds_with_stamps_at_start_and_end_are_the_same_periods(tmp_path, positions):
    spans = {
        "interval_start": ("2026-01-01T00:00Z", "2026-01-31T23:00Z"),
        "interval_end": ("2026-01-01T01:00Z", "2026-02-01T00:00Z"),
    }
    first, second = (
        finished(tmp_path / f"{index}.nc", "level", step="PT1H", position=position, span=spans[position])
        for index, position in enumerate(positions)
    )

    answer = check({"first": first, "second": second}, alignment=aligned(second, "mean"))

    assert not answer.problems
    assert not answer.products["first"][0].reduced


def test_a_rate_in_inches_beside_a_daily_amount_is_refused_with_its_unit():
    rate = direct("imperial", "rate", "PT1H", unit="in/h")
    amount = direct("daily", "amount", "P1D")

    answer = check({"first": rate, "second": amount}, alignment=aligned(amount, "sum"))

    assert "imperial" in messages(answer) and "in/h" in messages(answer)


@pytest.mark.parametrize(
    ("first_of", "second_of", "expected"),
    [
        (("amount", "P1D"), ("amount", "P1M"), True),
        (("amount", "P1M"), ("amount", "P1D"), False),
        (("amount", "P1M"), ("amount", "P1Y"), True),
        (("amount", "P1M"), ("amount", "P1M"), False),
    ],
)
def test_months_and_years_are_compared_over_four_fixed_years(first_of, second_of, expected):
    days = (date(2026, 1, 1), date(2026, 12, 31))
    first = direct("first_one", *first_of, days=days)
    second = direct("second_one", *second_of, days=days)

    answer = check({"first": first, "second": second}, alignment=aligned(second, "sum"))

    assert not answer.problems
    assert answer.products["first"][0].reduced is expected


def test_the_days_the_products_hold_do_not_change_the_answer():
    first = direct("first_one", "amount", "P1M", days=(date(2025, 1, 1), date(2025, 1, 31)))
    second = direct("second_one", "amount", "P1D")

    answer = check({"first": first, "second": second}, alignment=aligned(second, "sum"))

    assert not answer.problems
    assert not answer.products["first"][0].reduced


@pytest.mark.parametrize("days", [(date(2026, 2, 1), date(2026, 2, 28)), (date(2026, 1, 1), date(2027, 12, 31))])
def test_a_month_takes_from_several_periods_of_four_weeks_whatever_the_days(days):
    # Periods of 28 days can fit one February exactly; over the fixed years they cross months.
    first = direct("first_one", "level", "P28D", days=days)
    second = direct("second_one", "level", "P1M", days=days)

    answer = check({"first": first, "second": second}, alignment=aligned(second, "mean"))

    assert not answer.problems
    assert answer.products["first"][0].reduced


def test_readings_brought_to_periods_by_the_reducer():
    readings = direct("gauge", "level", "PT6M", time="instant", datum="NAVD88")
    daily = direct("daily", "level", "P1D", datum="NAVD88")

    answer = check({"first": readings, "second": daily}, alignment=aligned(daily, "mean"))

    assert not answer.problems
    after = answer.products["first"][0]
    assert (after.time, after.reduced, after.datum) == ("period", True, "NAVD88")


@pytest.mark.parametrize(
    ("first_of", "second_of"),
    [
        (("PT1H", "instant"), ("PT6M", "period")),
        (("PT6M", "period"), ("PT6M", "instant")),
    ],
)
def test_a_reading_beside_a_value_over_a_period_is_refused(first_of, second_of):
    first = direct("first_one", "level", first_of[0], time=first_of[1])
    second = direct("second_one", "level", second_of[0], time=second_of[1])

    answer = check({"first": first, "second": second}, alignment=aligned(second, "mean"))

    assert "instant" in messages(answer)


def test_two_readings_are_compared_without_a_reducer():
    first = direct("first_one", "level", "PT6M", time="instant")
    second = direct("second_one", "level", "PT1H", time="instant")

    answer = check({"first": first, "second": second}, alignment=aligned(second, "mean"))

    assert not answer.problems
    assert not answer.products["first"][0].reduced
    assert UNITS["level"] == answer.products["first"][0].unit
