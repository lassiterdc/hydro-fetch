"""What one input waits for and reads, and the state of a product day from all inputs."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, date, datetime, timedelta

import pytest

from hydro_fetch.query.span import (
    CoverageListing,
    DayState,
    InputDays,
    NeedState,
    input_days,
    product_day_state,
)

DAY = timedelta(days=1)
FIRST_DAY = date(2020, 10, 14)
FIRST_LOOKED_UP = date(2020, 10, 1)
LAST_LOOKED_UP = date(2026, 8, 12)


def _run(first: date, last: date) -> list[date]:
    return [first + DAY * step for step in range((last - first).days + 1)]


JULY = _run(date(2026, 7, 1), date(2026, 7, 31))
AUGUST_1 = date(2026, 8, 1)


def _listing(published_to: date = date(2026, 8, 10), **states: DayState) -> CoverageListing:
    """Published up to `published_to`, not published after it; `d20260712=...` overrides one day."""
    days = {
        day: DayState.published if day <= published_to else DayState.not_published
        for day in _run(FIRST_LOOKED_UP, LAST_LOOKED_UP)
    }
    for name, state in states.items():
        days[datetime.strptime(name, "d%Y%m%d").date()] = state
    return CoverageListing(
        dataset="mrms_2min",
        first=FIRST_LOOKED_UP,
        last=LAST_LOOKED_UP,
        looked_up_at=datetime(2026, 8, 12, tzinfo=UTC),
        days=days,
    )


def _input(
    need: Collection[date],
    *,
    listing: CoverageListing | None = None,
    lost: Collection[date] = (),
    closing_file: str | None = "same_day",
) -> InputDays:
    return input_days(listing or _listing(), need, set(lost), closing_file, FIRST_DAY)


@pytest.mark.parametrize(("closing_file", "extra"), [("same_day", []), (None, []), ("next_day", [AUGUST_1])])
def test_july_waits_for_and_reads_its_files_and_the_closing_one_of_the_next_day(
    closing_file: str | None, extra: list[date]
):
    needs = _input(JULY, closing_file=closing_file)
    assert list(needs.awaited) == JULY + extra
    assert list(needs.read) == JULY + extra
    assert (needs.listed, needs.listed_after, needs.state) == ((), (), NeedState.published)


@pytest.mark.parametrize(("closing_file", "last"), [("next_day", date(2026, 8, 9)), ("same_day", date(2026, 8, 10))])
def test_the_last_daily_product_day_follows_the_day_of_the_closing_file(closing_file: str, last: date):
    made = [
        day
        for day in _run(date(2026, 8, 7), date(2026, 8, 12))
        if product_day_state([_input([day], closing_file=closing_file)]) is NeedState.published
    ]
    assert made[-1] == last


@pytest.mark.parametrize(
    ("published_to", "state", "read_after"),
    [(date(2026, 8, 10), NeedState.published, (AUGUST_1,)), (date(2026, 7, 31), NeedState.published, ())],
)
def test_a_listed_1_august_is_read_when_published_and_never_waited_for(
    published_to: date, state: NeedState, read_after: tuple[date, ...]
):
    needs = _input(JULY, listing=_listing(published_to), lost=[AUGUST_1], closing_file="next_day")
    assert list(needs.awaited) == JULY
    assert needs.read == (*JULY, *read_after)
    assert needs.listed == ()
    assert needs.listed_after == (AUGUST_1,)
    assert needs.state is state


def test_an_unlisted_unpublished_1_august_stops_july_with_a_next_day_file():
    needs = _input(JULY, listing=_listing(date(2026, 7, 31)), closing_file="next_day")
    assert needs.state is NeedState.not_published


def test_a_listed_day_inside_the_span_is_read_when_it_closes_the_day_before():
    listed = date(2026, 7, 12)
    needs = _input(JULY, lost=[listed], closing_file="next_day")
    assert listed not in needs.awaited
    assert listed in needs.read
    assert needs.listed == (listed,)
    assert needs.listed_after == ()


@pytest.mark.parametrize("called", [DayState.not_published, DayState.unanswered, DayState.published])
def test_a_listed_day_does_not_stop_july_whatever_the_listing_calls_it(called: DayState):
    listed = date(2026, 7, 12)
    needs = _input(JULY, listing=_listing(d20260712=called), lost=[listed])
    assert needs.state is NeedState.published
    assert needs.listed == (listed,)
    assert listed not in needs.read


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ({"d20260712": DayState.not_published}, NeedState.not_published),
        ({"d20260712": DayState.unanswered}, NeedState.unknown),
        ({"d20260712": DayState.unanswered, "d20260720": DayState.not_published}, NeedState.not_published),
    ],
)
def test_an_awaited_day_that_is_missing_or_unanswered_decides_the_state(
    states: dict[str, DayState], expected: NeedState
):
    assert _input(JULY, listing=_listing(**states)).state is expected


def test_a_day_outside_the_listing_is_unknown_and_a_day_before_the_first_day_not_published():
    assert _input([LAST_LOOKED_UP + DAY]).state is NeedState.unknown
    assert _input([FIRST_DAY - DAY]).state is NeedState.not_published
    assert _input([FIRST_DAY]).state is NeedState.published
    assert _input([FIRST_LOOKED_UP - DAY]).state is NeedState.not_published


def test_every_day_of_a_leap_year_is_waited_for():
    assert len(_input(_run(date(2024, 1, 1), date(2024, 12, 31))).awaited) == 366


def test_a_single_listed_day_gives_no_work():
    listed = date(2026, 7, 12)
    needs = _input([listed], lost=[listed], closing_file="next_day")
    assert (needs.awaited, needs.read, needs.listed) == ((), (), (listed,))
    assert needs.state is NeedState.accepted_as_lost
    assert product_day_state([needs, needs]) is NeedState.accepted_as_lost


def test_a_day_is_lost_only_when_every_needed_day_of_every_input_is_listed():
    listed = date(2026, 7, 12)
    lost = _input([listed], lost=[listed])
    other = _input([listed])
    assert other.awaited == (listed,)
    assert product_day_state([lost, other]) is NeedState.published
    missing = _input([listed], listing=_listing(d20260712=DayState.not_published))
    assert product_day_state([lost, missing]) is NeedState.not_published


def test_two_inputs_one_read_a_day_ahead_end_on_day_7():
    to_day_10 = _listing(date(2026, 1, 10))
    to_day_8 = _listing(date(2026, 1, 8))
    made = [
        day
        for day in _run(date(2026, 1, 5), date(2026, 1, 12))
        if product_day_state([_input([day], listing=to_day_10), _input([day, day + DAY], listing=to_day_8)])
        is NeedState.published
    ]
    assert made[-1] == date(2026, 1, 7)


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (["published", "unknown", "not_published"], "not_published"),
        (["published", "unknown"], "unknown"),
    ],
)
def test_a_product_day_takes_the_worst_state_of_its_inputs(states: list[str], expected: str):
    inputs = [InputDays((), (), (), (), NeedState(state)) for state in states]
    assert product_day_state(inputs) is NeedState(expected)
