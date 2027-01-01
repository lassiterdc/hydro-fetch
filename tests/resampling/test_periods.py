"""Periods, overlaps, shares and the rule for dividing a value."""

from __future__ import annotations

import numpy as np
import pytest

from hydro_fetch.product.options import OptionRefused
from hydro_fetch.resampling.aggregate import apply
from hydro_fetch.resampling.periods import input_periods, periods, step_seconds
from hydro_fetch.resampling.share import divisible
from tests.resampling.products import day, reading_of, reduce, sampled, stamps

ONE_DAY = (day(1), day(1))


@pytest.mark.parametrize("timestep", ["PT7M", "P2D", "P1M", "PT0S", "1h", None])
def test_a_time_step_that_does_not_divide_a_day_is_refused(timestep):
    with pytest.raises(ValueError, match="divides a UTC day"):
        step_seconds(timestep)


def test_periods_count_from_midnight_whatever_the_first_stamp():
    wanted = periods("PT1H", (day(1), day(2)))
    assert len(wanted.starts) == 48
    assert wanted.starts[0] == np.datetime64("2026-01-01T00:00", "ns").astype("int64")


@pytest.mark.parametrize(
    ("times", "position"),
    [
        (stamps("2026-01-01T00:05", "2026-01-01T03:00", 60), "interval_start"),
        (stamps("2026-01-01T00:00", "2026-01-01T03:00", 60)[[0, 0, 1]], "interval_start"),
        (stamps("2026-01-01T00:00", "2026-01-01T03:00", 60), None),
    ],
    ids=["off the step", "repeated", "no position"],
)
def test_input_stamps_that_cannot_be_read_are_refused(times, position):
    with pytest.raises(ValueError):
        input_periods(times, "PT1H", position)


def test_a_gap_of_four_hours_stays_a_gap_from_five_to_two_minutes():
    times = np.concatenate(
        [stamps("2026-01-01T00:00", "2026-01-01T02:00", 5), stamps("2026-01-01T06:00", "2026-01-01T08:00", 5)]
    )
    out = apply(sampled(np.ones(len(times)), times, "PT5M"), reduce("sum", "PT2M"), ONE_DAY)
    values, share = out.values.values, out.time_share.values
    assert np.isnan(values[60:180]).all() and (share[60:180] == 0).all()
    np.testing.assert_allclose(values[:60], 2 / 60)
    np.testing.assert_allclose(share[180:240], 1)


def test_five_to_two_and_on_to_fifteen_minutes_keeps_the_total():
    times = stamps("2026-01-01T00:00", "2026-01-02T00:00", 5)
    rates = np.random.default_rng(0).random(len(times)) * 10
    two = apply(sampled(rates, times, "PT5M"), reduce("sum", "PT2M"), ONE_DAY)
    ten = apply(two, reduce("sum", "PT15M"), ONE_DAY)
    np.testing.assert_allclose(float(ten.values.sum()), rates.sum() * 5 / 60, rtol=1e-12)


def test_a_partly_measured_hour_is_not_divided_and_two_add_into_a_day():
    times = stamps("2026-01-01T00:00", "2026-01-01T02:00", 60)
    given = sampled([1.0, 3.0], times, "PT1H", kind="amount", time_share=[0.5, 1.0])
    minutes = apply(given, reduce("sum", "PT5M"), ONE_DAY)
    assert np.isnan(minutes.values.values[:12]).all() and (minutes.time_share.values[:12] == 0).all()
    np.testing.assert_allclose(minutes.values.values[12:24], 0.25)
    daily = apply(given, reduce("sum", "P1D"), ONE_DAY)
    assert daily.values.values.tolist() == [4.0]
    assert daily.time_share.values.tolist() == [1.5 / 24]


def test_stamps_at_the_end_and_at_the_start_give_the_same_days():
    starts = stamps("2026-01-01T00:00", "2026-01-03T00:00", 60)
    rates = np.arange(48.0)
    at_start = apply(sampled(rates, starts, "PT1H"), reduce("sum", "P1D"), (day(1), day(2)))
    ends = sampled(rates, starts + np.timedelta64(1, "h"), "PT1H", position="interval_end")
    at_end = apply(ends, reduce("sum", "P1D"), (day(1), day(2)))
    np.testing.assert_array_equal(at_end.values, at_start.values)
    assert at_end.position == at_start.position == "interval_start"
    np.testing.assert_array_equal(at_end.values["time"], starts[[0, 24]])


@pytest.mark.parametrize(
    # Rates of 1 to 31 mm/h every two minutes: the stamps 00:00 to 00:58 hold 1 to 30.
    ("option", "hand"),
    [("from_stamp", sum(range(1, 31)) / 30), ("to_stamp", sum(range(2, 32)) / 30)],
)
def test_the_two_readings_of_a_rate_give_the_totals_worked_out_by_hand(option, hand):
    times = stamps("2026-01-01T00:00", "2026-01-01T01:02", 2)
    given = sampled(np.arange(1.0, 32.0), times, "PT2M", position="instantaneous")
    with pytest.raises(OptionRefused, match="accepts no row"):
        apply(given, reduce("sum", "PT1H"), ONE_DAY)
    period = apply(given, reading_of(option), ONE_DAY)
    hours = apply(period, reduce("sum", "PT1H"), ONE_DAY)
    assert hours.values.values[0] == pytest.approx(hand, rel=1e-12)


@pytest.mark.parametrize(
    ("direction", "along", "across", "recorded", "expected"),
    [
        ("time", 1.0, 0.5, False, True),
        ("time", 1.0, 0.5, True, False),
        ("time", 0.5, 1.0, False, False),
        ("area", 1.0, 0.5, True, False),
        ("area", 1.0, 0.5, False, True),
    ],
)
def test_a_value_is_divided_only_when_its_parts_cannot_be_missing(direction, along, across, recorded, expected):
    decision = "temporal_reducer" if direction == "time" else "spatial_method"
    steps = [type("Step", (), {"decision": decision})()] if recorded else []
    time, area = (along, across) if direction == "time" else (across, along)
    assert bool(divisible(direction, np.array(time), np.array(area), steps)) is expected
