"""Reviewer tests of the functions a request runs on the registry facts before retrieval."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from hydro_fetch.product.options import OptionRefused, days_read, follow_kind

LEVEL = {"kind": "level", "time": "instant"}
RATE = {"kind": "rate", "time": "instant"}


@pytest.mark.parametrize(
    "inputs",
    [{"input": RATE, "source": LEVEL}, {"source": RATE, "input": LEVEL}],
    ids=["input_first", "source_first"],
)
def test_an_input_under_source_is_checked_beside_one_under_input(inputs):
    """The entry for `input` also applies to `source`, and all inputs in one role must match."""
    with pytest.raises(OptionRefused):
        follow_kind("delivery_units", "linear", inputs)


@pytest.mark.parametrize(
    "stamp",
    [
        "2024-07-31T20:00:00-05:00",
        datetime(2024, 7, 31, 20, tzinfo=timezone(timedelta(hours=-5))),
    ],
    ids=["text", "datetime"],
)
def test_a_timestamp_with_an_offset_is_read_as_its_utc_day(stamp):
    """Days read are whole UTC days, and 20:00 at -05:00 on 31 July is 1 August in UTC."""
    assert days_read([], (stamp, stamp)) == (date(2024, 8, 1), date(2024, 8, 1))
