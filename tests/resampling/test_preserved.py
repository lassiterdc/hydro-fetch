"""The preserved methods: resolved with `pre_refactor_method=True`, and what they keep of the old rules."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import divergence_ledger
from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import reconstruct_identity
from hydro_fetch.product.options import load_registry, resolve
from hydro_fetch.query.request import resolve_project
from hydro_fetch.resampling import legacy
from hydro_fetch.resampling.aggregate import aggregate, apply
from hydro_fetch.resampling.align import Axis, align
from hydro_fetch.resampling.periods import nanoseconds
from hydro_fetch.resampling.share import ResamplingError, Sampled
from tests.query.test_command import write_estate
from tests.query.test_request import entry, fetch, listing
from tests.resampling.products import RUN, product, register, requested, sampled, stamps

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAY = date(2026, 1, 1)


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    register(tmp_path_factory.mktemp("registry"), monkeypatch)


def test_a_product_resolved_with_the_preserved_method_scales_the_total_up_and_says_so(tmp_path):
    """1 mm/h with 6 of 24 hours missing: 24 mm preserved, 18 mm current."""
    values = np.ones((24, 2, 2))
    values[6:12] = np.nan
    parent = product(tmp_path / "hours.nc", "radar", stamps("2026-01-01T00", "2026-01-02T00", 60), values, "PT1H")
    step = {"decision": "temporal_reducer", "option": "sum", "settings": {"timestep": "P1D", "smallest_share": 0.5}}
    data = fetch(
        products={"daily": entry(timestep="P1D", steps=[step], **{"class": "grid"})},
        location={"points": "gages.geojson", "buffer": {"distance": 0.1, "unit": "km"}},
        time={"first": str(DAY), "last": str(DAY)},
    )
    estate = write_estate(tmp_path, data, point=(1.0, 1.0))
    covered = listing(first=date(2025, 12, 31), last=date(2026, 1, 2), published_to=date(2026, 1, 2))

    found = {}
    for preserved in (False, True):
        made = resolve_project(
            "demo",
            "demo",
            [covered],
            estate=estate,
            machine="desk",
            registry=load_registry(),
            pre_refactor_method=preserved,
        )
        out = aggregate(
            [parent],
            made.steps("daily"),
            tmp_path / f"{preserved}.nc",
            format="netcdf",
            days=(DAY, DAY),
            requested_extent=requested((DAY, DAY)),
            lost_days={},
            run_context=RUN,
            memory=8000,
        )
        with open_artifact(out) as opened:
            total = opened["rain"].values.copy()
            share = opened["rain_time_share"].values.copy()
        (written,) = reconstruct_identity(out).steps
        found[preserved] = (total, share, written)

    current, preserved_total = found[False], found[True]
    np.testing.assert_array_equal(current[0], 18.0)
    np.testing.assert_array_equal(preserved_total[0], 24.0)
    np.testing.assert_array_equal(preserved_total[1], 0.75)
    assert current[2].option == "sum" and "pair_id" not in current[2].settings
    assert preserved_total[2].option == "sum_scaled_up"
    assert preserved_total[2].settings["pair_id"] == "total-scaled-up"
    assert preserved_total[2].settings["ledger_version"] == divergence_ledger.load().version


def test_every_fourth_year_has_366_days_and_amounts_are_scaled_by_their_number():
    start = int(nanoseconds(np.array(["1900-01-01"], dtype="datetime64[ns]"))[0])
    mean = np.array([1.0])
    seconds = 365 * 86_400

    assert legacy.scaled_up(mean, start, "P1Y", seconds)[0] == 366 * 24
    assert legacy.scaled_up(mean, start, "P1Y", seconds, amounts_of="P1D")[0] == 366
    assert legacy.scaled_up(mean, start, "P1Y", seconds, amounts_of="P1M")[0] == 12


# Readings of 6 mm/h at 00:00 and 3 mm/h at 04:00, every 2 minutes declared: the totals of the first
# four hours, in mm, are those the ledger rows of the two readings state.
GAP = (("from_stamp", "fill_forward", 0.2, 24.0), ("to_stamp", "fill_backward", 0.1, 12.05))


@pytest.mark.parametrize(("current", "preserved", "current_total", "old_total"), GAP)
def test_a_gap_is_filled_by_the_preserved_reading_only(current, preserved, current_total, old_total):
    times = np.array(["2026-01-01T00:00", "2026-01-01T04:00"], dtype="datetime64[ns]")
    given = sampled([6.0, 3.0], times, "PT2M", position="instantaneous")
    end = np.datetime64("2026-01-01T04:00", "ns")

    def total(option: str, minutes: int) -> float:
        out = apply(given, resolve("instant_rate_period", option), (DAY, DAY))
        values = out.values.values
        stamped = out.values["time"].values
        inside = stamped <= end if out.position == "interval_end" else stamped < end
        return float(values[inside].sum() * minutes / 60)

    assert total(current, 2) == pytest.approx(current_total)
    assert total(preserved, 1) == pytest.approx(old_total)


def test_a_missing_reading_is_carried_forward_and_kept_backward():
    times = stamps("2026-01-01T00:00", "2026-01-01T00:03", 1)
    given = sampled([5.0, np.nan, 7.0], times, "PT1M", position="instantaneous")

    forward = apply(given, resolve("instant_rate_period", "fill_forward"), (DAY, DAY)).values.values
    backward = apply(given, resolve("instant_rate_period", "fill_backward"), (DAY, DAY)).values.values

    np.testing.assert_array_equal(forward[:4], [5.0, 5.0, 7.0, 7.0])
    np.testing.assert_array_equal(backward, [5.0, np.nan, 7.0])


def test_the_one_area_average_aligns_like_any_method_and_refuses_a_single_cell():
    source = Grid("EPSG:4326", (0, 4), (0, 4), 4, 4)
    times = stamps("2026-01-01T00", "2026-01-01T02", 60)
    centres = [0.5, 1.5, 2.5, 3.5]
    values = xr.DataArray(
        np.arange(32.0).reshape(2, 4, 4),
        coords={"time": times, "y": centres[::-1], "x": centres},
        dims=("time", "y", "x"),
    )
    given = Sampled(values, None, None, "rate", "mm/h", "PT1H", "interval_start", grid=source)
    method = resolve("spatial_method", "average_one_area")

    def onto(cells: int) -> Sampled:
        target = Grid("EPSG:4326", (0, 4), (0, 4), cells, cells)
        axis = Axis(target, times, "PT1H", "interval_start")
        return align(given, axis, method=method, smallest_share=1.0)

    out = onto(2)

    np.testing.assert_array_equal(out.values.values[0], [[2.5, 4.5], [10.5, 12.5]])
    assert out.steps[-1].option == "average_one_area"
    with pytest.raises(ResamplingError, match="two cells or more"):
        onto(1)
