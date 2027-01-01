"""Each cell of the reducer table, and what a partly measured period holds."""

from __future__ import annotations

import numpy as np
import pytest

from hydro_fetch.product.options import OptionRefused
from hydro_fetch.resampling import reducers
from hydro_fetch.resampling.aggregate import apply
from hydro_fetch.resampling.periods import periods
from hydro_fetch.resampling.share import ResamplingError
from tests.resampling.products import day, reduce, sampled, stamps

ONE_DAY = (day(1), day(1))
HOURS = stamps("2026-01-01T00:00", "2026-01-02T00:00", 60)
# Two hours of 2 and 6, as each kind and instant or period.
INPUTS = {
    "rate": ("rate", "interval_start"),
    "amount": ("amount", "interval_start"),
    "readings": ("level", "instantaneous"),
    "levels": ("level", "interval_start"),
}


def two_hours(name: str):
    kind, position = INPUTS[name]
    return sampled([2.0, 6.0], HOURS[:2], "PT1H", kind=kind, position=position)


@pytest.mark.parametrize(
    ("option", "given", "value", "kind", "unit", "position"),
    [
        ("sum", "rate", 8.0, "amount", "mm", "interval_start"),
        ("sum", "amount", 8.0, "amount", "mm", "interval_start"),
        ("mean", "rate", 4.0, "rate", "mm/h", "interval_start"),
        ("mean", "amount", 4.0, "rate", "mm/h", "interval_start"),
        ("mean", "readings", 4.0, "level", "m", "interval_start"),
        ("mean", "levels", 4.0, "level", "m", "interval_start"),
        ("max", "rate", 6.0, "rate", "mm/h", "interval_start"),
        ("max", "readings", 6.0, "level", "m", "interval_start"),
        ("max", "levels", 6.0, "level", "m", "interval_start"),
        ("min", "rate", 2.0, "rate", "mm/h", "interval_start"),
        ("min", "readings", 2.0, "level", "m", "interval_start"),
        ("min", "levels", 2.0, "level", "m", "interval_start"),
        ("instantaneous", "readings", 2.0, "level", "m", "instantaneous"),
    ],
)
def test_an_accepted_pair_gives_what_the_table_states(option, given, value, kind, unit, position):
    out = apply(two_hours(given), reduce(option, "P1D"), ONE_DAY)
    assert out.values.values.tolist() == [value]
    assert (out.kind, out.unit, out.position, out.timestep) == (kind, unit, position, "P1D")
    np.testing.assert_array_equal(out.values["time"], HOURS[:1])


@pytest.mark.parametrize(
    ("function", "given"),
    [
        ("total", "readings"),
        ("total", "levels"),
        ("largest", "amount"),
        ("smallest", "amount"),
        ("reading", "rate"),
        ("reading", "amount"),
        ("reading", "levels"),
    ],
)
def test_a_refused_pair_is_refused_by_the_step_and_by_its_function(function, given):
    option = {"total": "sum", "largest": "max", "smallest": "min", "reading": "instantaneous"}[function]
    with pytest.raises(OptionRefused):
        apply(two_hours(given), reduce(option, "P1D"), ONE_DAY)
    with pytest.raises(ResamplingError, match="does not accept"):
        getattr(reducers, function)(two_hours(given), periods("P1D", ONE_DAY), timestep="P1D", smallest_share=0)


@pytest.mark.parametrize("option", ["sum", "mean"])
def test_sum_and_mean_take_the_unit_of_the_registry_only(option):
    given = sampled([2.0], HOURS[:1], "PT1H", unit="in/h")
    with pytest.raises(ResamplingError, match="mm/h"):
        apply(given, reduce(option, "P1D"), ONE_DAY)


@pytest.mark.parametrize("marked", [False, True], ids=["absent", "marked"])
def test_six_hours_missing_give_18_mm_and_a_share_of_three_quarters(marked):
    rates = np.ones(24)
    rates[6:12] = np.nan
    times = HOURS if marked else HOURS[np.isfinite(rates)]
    given = sampled(rates if marked else np.ones(18), times, "PT1H")
    out = apply(given, reduce("sum", "P1D", 0.75), ONE_DAY)
    assert (out.values.values.tolist(), out.time_share.values.tolist()) == ([18.0], [0.75])
    strict = apply(given, reduce("sum", "P1D", 0.8), ONE_DAY)
    assert np.isnan(strict.values.values).all() and strict.time_share.values.tolist() == [0.75]


@pytest.mark.parametrize(
    ("times", "rates", "value", "share"),
    [
        (HOURS[:0], [], np.nan, 0),
        (HOURS, [np.nan] * 24, np.nan, 0),
        (HOURS[:1], [1.0], 1.0, 1 / 24),
        (HOURS, [1.0] + [np.nan] * 23, 1.0, 1 / 24),
        (HOURS, [0.0] * 24, 0.0, 1),
    ],
    ids=["no hour", "all marked", "one hour", "one hour marked", "dry"],
)
def test_with_a_smallest_share_of_zero_only_what_was_measured_counts(times, rates, value, share):
    out = apply(sampled(rates, times, "PT1H"), reduce("sum", "P1D", 0), ONE_DAY)
    np.testing.assert_array_equal(out.values.values, [value])
    np.testing.assert_array_equal(out.time_share.values, [share])


def test_a_daily_mean_measured_for_18_hours_counts_for_18():
    days = stamps("2026-01-01T00:00", "2026-01-03T00:00", 1440)
    given = sampled([1.0, 3.0], days, "P1D", time_share=[0.75, 1.0])
    total = apply(given, reduce("sum", "P1D"), ONE_DAY)
    assert total.values.values.tolist() == [18.0]
    both = (day(1), day(2))
    for option, value in (("sum", 18 + 72), ("mean", (18 + 72) / 42)):
        out = apply(given, reduce(option, "P1D"), both)
        assert float(out.values[:1].values[0]) == (18.0 if option == "sum" else 1.0), option
        hours = reducers.total if option == "sum" else reducers.mean
        # Both days in one new period: the shares weight each day by the time it was measured.
        one = periods("P1D", ONE_DAY)
        wide = type(one)("P2D", 2 * 86400, one.starts, one.starts + 2 * 86400 * 10**9)
        joined = hours(given, wide, timestep="P2D", smallest_share=0)
        assert joined.values.values.tolist() == [pytest.approx(value, rel=1e-12)], option
        assert joined.time_share.values.tolist() == [42 / 48], option


def test_the_reading_at_midnight_belongs_to_the_day_it_begins():
    times = stamps("2026-01-01T23:00", "2026-01-02T02:00", 60)
    given = sampled([1.0, 5.0, 2.0], times, "PT1H", kind="level", position="instantaneous")
    both = (day(1), day(2))
    highest = apply(given, reduce("max", "P1D"), both)
    assert highest.values.values.tolist() == [1.0, 5.0]
    assert highest.time_share.values.tolist() == [1 / 24, 2 / 24]
    at_start = apply(given, reduce("instantaneous", "P1D"), both)
    np.testing.assert_array_equal(at_start.values.values, [np.nan, 5.0])
    assert at_start.time_share.values.tolist() == [0, 1]


def test_the_area_share_is_weighted_by_the_time_measured():
    given = sampled([1.0, 1.0], HOURS[:2], "PT1H", time_share=[1.0, 0.5], area_share=[1.0, 0.4])
    out = apply(given, reduce("sum", "P1D"), ONE_DAY)
    assert out.area_share.values.tolist() == [pytest.approx((1.0 + 0.4 * 0.5) / 1.5)]


def test_a_result_of_another_kind_than_stated_fails(monkeypatch):
    def wrong(given, wanted, **settings):
        return given

    monkeypatch.setattr(reducers, "total", wrong)
    with pytest.raises(ResamplingError, match="is stated"):
        apply(two_hours("rate"), reduce("sum", "P1D"), ONE_DAY)
