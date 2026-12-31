"""Reviewer cases of table T3 for the day rules that the builder's tests do not reach."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from hydro_fetch.query.span import (
    CoverageListing,
    DayState,
    NeedState,
    input_days,
    product_day_state,
)

DAY = timedelta(days=1)


def _run(first: date, last: date) -> list[date]:
    return [first + DAY * step for step in range((last - first).days + 1)]


def _listing(published_from: date, published_to: date, **states: DayState) -> CoverageListing:
    first, last = date(2020, 10, 1), date(2026, 9, 30)
    days = {
        day: DayState.published if published_from <= day <= published_to else DayState.not_published
        for day in _run(first, last)
    }
    for name, state in states.items():
        days[datetime.strptime(name, "d%Y%m%d").date()] = state
    return CoverageListing(
        dataset="d", first=first, last=last, looked_up_at=datetime(2026, 10, 1, tzinfo=UTC), days=days
    )


ALL = _listing(date(2020, 10, 14), date(2026, 8, 10))
FIRST = date(2020, 10, 14)


def test_the_first_day_of_two_inputs_one_read_a_day_back():
    late = _listing(date(2026, 1, 3), date(2026, 1, 31))
    early = _listing(date(2026, 1, 5), date(2026, 1, 31))
    made = [
        day
        for day in _run(date(2026, 1, 1), date(2026, 1, 10))
        if product_day_state(
            [
                input_days(late, [day], set(), "same_day", FIRST),
                input_days(early, [day - DAY, day], set(), "same_day", FIRST),
            ]
        )
        is NeedState.published
    ]
    assert made[0] == date(2026, 1, 6)


def test_the_months_that_can_be_made_between_the_first_and_last_published_day():
    months = [date(year, month, 1) for year in range(2020, 2027) for month in range(1, 13)]
    made = []
    for first, following in zip(months, months[1:], strict=False):
        needs = input_days(ALL, _run(first, following - DAY), set(), "same_day", FIRST)
        if needs.state is NeedState.published:
            made.append(first)
    assert (made[0], made[-1]) == (date(2020, 11, 1), date(2026, 7, 1))


def test_a_day_listed_in_august_is_no_part_of_july():
    july = _run(date(2026, 7, 1), date(2026, 7, 31))
    needs = input_days(ALL, july, {date(2026, 8, 15)}, "next_day", FIRST)
    assert (needs.listed, needs.listed_after) == ((), ())


def test_a_listed_1_august_is_not_touched_by_a_file_that_closes_on_the_same_day():
    july = _run(date(2026, 7, 1), date(2026, 7, 31))
    needs = input_days(ALL, july, {date(2026, 8, 1)}, "same_day", FIRST)
    assert needs.listed_after == ()
    assert date(2026, 8, 1) not in needs.read


def test_an_unanswered_listed_closing_day_is_not_read_and_does_not_stop_the_day_before():
    listing = _listing(date(2020, 10, 14), date(2026, 8, 10), d20260801=DayState.unanswered)
    needs = input_days(listing, [date(2026, 7, 31)], {date(2026, 8, 1)}, "next_day", FIRST)
    assert needs.read == (date(2026, 7, 31),)
    assert needs.listed_after == (date(2026, 8, 1),)
    assert needs.state is NeedState.published


def test_the_other_dataset_still_waits_for_and_reads_the_day_one_dataset_lists():
    listed = date(2026, 7, 12)
    july = _run(date(2026, 7, 1), date(2026, 7, 31))
    one = input_days(ALL, july, {listed}, "same_day", FIRST)
    other = input_days(ALL, july, set(), "same_day", FIRST)
    assert listed not in one.awaited
    assert listed in other.awaited and listed in other.read
    assert product_day_state([one, other]) is NeedState.published


def test_a_listed_last_day_is_passed_over():
    listed = date(2026, 8, 10)
    states = {
        day: product_day_state([input_days(ALL, [day], {listed}, "same_day", FIRST)])
        for day in _run(date(2026, 8, 8), date(2026, 8, 12))
    }
    assert states[listed] is NeedState.accepted_as_lost
    assert max(day for day, state in states.items() if state is NeedState.published) == date(2026, 8, 9)
