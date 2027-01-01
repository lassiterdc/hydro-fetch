"""Reviewer tests: the axis `align` hands back, and months and years as input."""

from __future__ import annotations

from datetime import date

import numpy as np

from hydro_fetch.product.container import open_artifact
from hydro_fetch.resampling.aggregate import aggregate
from hydro_fetch.resampling.align import Axis, align
from hydro_fetch.resampling.share import ResamplingError
from tests.resampling import products
from tests.resampling.products import reduce, register, sampled, stamps


def test_the_reading_at_the_start_does_not_leave_an_axis_stamped_at_the_end():
    given = sampled(
        np.arange(30.0),
        stamps("2026-01-01T00:00", "2026-01-01T03:00", 6),
        "PT6M",
        kind="level",
        position="instantaneous",
    )
    wanted = np.array(["2026-01-01T01:00", "2026-01-01T02:00"], dtype="datetime64[ns]")

    try:
        out = align(given, Axis(None, wanted, "PT1H", "interval_end"), reducer=reduce("instantaneous", "PT1H"))
    except ResamplingError:
        return  # refusing the pair is as good: nothing is handed back on another axis

    np.testing.assert_array_equal(out.values["time"].values, wanted)


def test_a_reducer_makes_the_months_of_a_monthly_axis():
    # `query` answers "reduce" for daily amounts beside a monthly product, so `align` has to make them.
    given = sampled(np.ones(59), stamps("2026-01-01", "2026-03-01", 1440), "P1D", kind="amount")
    wanted = np.array(["2026-01-01", "2026-02-01"], dtype="datetime64[ns]")

    out = align(given, Axis(None, wanted, "P1M", "interval_start"), reducer=reduce("sum", "P1M"))

    np.testing.assert_array_equal(out.values.values, [31.0, 28.0])
    np.testing.assert_array_equal(out.values["time"].values, wanted)


def test_a_monthly_parent_with_a_listed_day_inside_a_month_still_gives_its_year(tmp_path, monkeypatch):
    # No month begins on the listed day, so each counts (DR-8).
    register(tmp_path, monkeypatch)
    write = products.FromRequest
    lost = {"radar": ["2024-07-12"]}
    monkeypatch.setattr(products, "FromRequest", lambda source, got, steps, _: write(source, got, steps, lost))
    months = np.arange(np.datetime64("2024-01"), np.datetime64("2025-01")).astype("datetime64[ns]")
    parent = products.product(tmp_path / "in.nc", "radar", months, np.ones((12, 1, 1)), "P1M")
    days = (date(2024, 1, 1), date(2024, 12, 31))

    out = aggregate(
        [parent],
        [products.reduce("sum", "P1Y")],
        tmp_path / "out.nc",
        format="netcdf",
        days=days,
        requested_extent=products.requested(days),
        lost_days=lost,
        run_context=products.RUN,
        memory=8000,
    )

    with open_artifact(out) as data:
        assert data["rain"].values.ravel().tolist() == [24 * 366]
