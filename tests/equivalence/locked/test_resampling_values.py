"""The current resampling methods against the old texts, on fully measured periods and cells.

The old text runs as the corpus tests lift it. Where data is missing the two differ on purpose,
and the corpus compares those cases with the preserved methods. The bounds are those the developer
ruled in G1Q1.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.equivalence.lift_runner import Case, lift, run_lift
from hydro_fetch.product.grid import Grid
from hydro_fetch.resampling import grids, reducers
from hydro_fetch.resampling.grids import Window
from hydro_fetch.resampling.instants import to_stamp
from hydro_fetch.resampling.periods import INSTANT, wanted_periods
from hydro_fetch.resampling.share import Sampled, in_time

from ..corpus import resampling as corpus

TOTAL_RELATIVE = 1e-12
GRID_ABSOLUTE = 1e-9  # mm/h
BLOCK = 250


def _sampled(values: xr.DataArray, kind: str, timestep: str, position: str = "interval_start", **facts) -> Sampled:
    unit = {"rate": "mm/h", "amount": "mm"}[kind]
    return Sampled(values, None, None, kind, unit, timestep, position, **facts)


def _current(reducer, values: xr.DataArray, kind: str, timestep: str, new: str, days) -> np.ndarray:
    given = _sampled(values, kind, timestep)
    parts = [reducer(given, run, timestep=new, smallest_share=1.0) for run in wanted_periods(new, days)]
    return in_time(parts).values.values


def _old(declaration, picker, case: str) -> dict[str, Any]:
    return dict(run_lift(corpus.ROOT, declaration, picker, case=case).outputs)


def _series(times: np.ndarray, values: np.ndarray) -> xr.DataArray:
    return xr.DataArray(values, coords={"time": times}, dims=("time", "latitude", "longitude")[: values.ndim])


def _hours(start: str, count: int) -> np.ndarray:
    return np.datetime64(start, "ns") + np.arange(count) * np.timedelta64(1, "h")


def _agree(capsys, label: str, old: Any, new: Any) -> None:
    """Both sides have a value everywhere, and the relative difference is within the ruled bound."""
    old, new = np.asarray(old, dtype="float64"), np.asarray(new, dtype="float64")
    assert old.shape == new.shape and np.isfinite(old).all() and np.isfinite(new).all()
    largest = float(np.max(np.abs(new - old) / np.abs(old)))
    with capsys.disabled():
        print(f"\n{label}: largest relative difference {largest:.3g}")
    assert largest <= TOTAL_RELATIVE


def test_hourly_and_daily_totals(capsys):
    old = _old(corpus._prepare_db, corpus._pick_db_complete, "complete")
    times = pd.to_datetime(corpus._times_db(False)).to_numpy().astype("datetime64[ns]")
    days = (times[0].astype("datetime64[D]").item(),) * 2
    hourly = _current(reducers.total, _series(times, corpus._rates_db(False)), "rate", "PT15M", "PT1H", days)
    daily = _current(reducers.total, _series(_hours("2015-01-01", 24), hourly), "amount", "PT1H", "P1D", days)
    _agree(capsys, "hourly totals", old["hourly_total"].values, hourly)
    _agree(capsys, "daily total of hourly totals", old["daily_total"].values, daily)


def test_yearly_total(capsys):
    old = _old(corpus._prepare_ha, corpus._pick_ha_complete, "complete")["yearly_total"]
    values = corpus._ha_values(False)()
    times = pd.to_datetime(values["times"])
    held = times.year == 2015  # 2016 holds 10 days, where the two differ on purpose
    amounts = _series(times[held].to_numpy().astype("datetime64[ns]"), values["rates"][held])
    days = (pd.Timestamp("2015-01-01").date(), pd.Timestamp("2015-12-31").date())
    new = _current(reducers.total, amounts, "amount", "P1D", "P1Y", days)
    _agree(capsys, "yearly total", old["rainrate"].sel(time=[2015]).values, new)


@pytest.mark.parametrize(
    ("case", "month", "hours"),
    [("complete", "2015-01", 744), ("february", "2015-02", 672)],
    ids=["january", "february"],
)
def test_monthly_total_of_a_series(capsys, case, month, hours):
    old = _old(corpus._prepare_a1_month, corpus._pick_a1_month_complete, case)["monthly_total"]
    rates = np.array([1.0 + 0.001 * hour for hour in np.arange(1.0, hours + 1.0)])
    first = pd.Timestamp(month)
    days = (first.date(), (first + pd.offsets.MonthEnd(0)).date())
    new = _current(reducers.total, _series(_hours(f"{month}-01", hours), rates), "rate", "PT1H", "P1M", days)
    _agree(capsys, f"monthly total of {month}", old.values, new)


def test_daily_total_of_a_series(capsys):
    old = _old(corpus._prepare_a1_day, corpus._pick_a1_day_complete, "complete")["daily_total"]
    rates = np.array([1.0 + 0.01 * hour for hour in np.arange(1.0, 25.0)])
    days = (pd.Timestamp("2015-01-01").date(),) * 2
    new = _current(reducers.total, _series(_hours("2015-01-01", 24), rates), "rate", "PT1H", "P1D", days)
    _agree(capsys, "daily total of a series", old.values, new)


def test_written_daily_totals(capsys):
    old = _old(corpus._prepare_a1_totals, corpus._pick_a1_totals_complete, "complete")["daily_total"]
    values = corpus._a1_totals_values(False)()
    times = pd.to_datetime(values["times"]).to_numpy().astype("datetime64[ns]")
    days = (pd.Timestamp("2015-01-01").date(), pd.Timestamp("2015-01-02").date())
    new = _current(reducers.total, _series(times, values["rates"]), "rate", "PT1H", "P1D", days)
    # The month of the case holds 48 of 744 hours, so the monthly totals differ on purpose.
    _agree(capsys, "written daily totals", old.values, new)


def _minutes_case():
    """A gage with a reading at every minute of one hour."""
    times = [f"2015-01-01T00:{minute:02d}:00" for minute in range(60)]
    rates = np.random.default_rng(3).random(60) * 20
    return {
        "gage_ids": ["A"] * 60,
        "times": times,
        "rates": rates,
        "lats": np.array([36.0] * 60),
        "lons": np.array([-76.0] * 60),
    }


@lift(
    corpus.A2_ROW,
    adapted=True,
    cases={"minutes": Case(values=_minutes_case, build=corpus._build_convert_15min)},
)
def _minutes(loaded):
    return {"inches_per_mm": 1.0 / 25.4}, {"builtins._hydro_fetch_case": loaded}


def test_quarter_hours_of_a_gage(capsys):
    old = _old(_minutes, corpus._pick_convert_15min, "minutes")
    case = _minutes_case()
    # The old code read a value as holding from one minute before the shifted stamp: the shift of the ledger row.
    stamps = pd.to_datetime(case["times"]).to_numpy().astype("datetime64[ns]") + np.timedelta64(1, "m")
    days = (pd.Timestamp("2015-01-01").date(),) * 2
    given = _sampled(_series(stamps, case["rates"]), "rate", "PT1M", INSTANT)
    held = in_time([to_stamp(given, run) for run in wanted_periods("PT1M", days)])
    parts = [reducers.mean(held, run, timestep="PT15M", smallest_share=1.0) for run in wanted_periods("PT15M", days)]
    new = in_time(parts).values.values
    _agree(capsys, "quarter hours of a gage", old["precip_mm_per_hour"], new[:4])
    assert np.isnan(new[4:]).all()


# ---- regridding: 600 x 600 cells of 0.01 degree onto 1/120 degree and back ----


def _centres(low: float, step: float, count: int) -> np.ndarray:
    return low + (np.arange(count) + 0.5) * step


def _field(cells: int, step: float) -> dict[str, Any]:
    rng = np.random.default_rng(2)
    values = rng.gamma(0.6, 5.0, (cells, cells))
    values[rng.random((cells, cells)) < 0.02] = np.nan
    return values


# The input and the target of each direction as (low edge, step, cells); the target lies inside the input.
_DIRECTIONS = {
    # Half a target cell off, so that borders of the input blocks cut target cells.
    "finer": ((0.0, 0.01, 600), (60.5 / 120, 1 / 120, 600)),
    "coarser": ((0.0, 1 / 120, 720), (0.5, 0.01, 500)),
}


def _regridding_values(direction: str):
    (low, step, cells), (target_low, target_step, targets) = _DIRECTIONS[direction]

    def values():
        return {
            "source_latitude": _centres(low, step, cells),
            "source_longitude": _centres(low, step, cells),
            "source": _field(cells, step),
            "target_latitude": _centres(target_low, target_step, targets),
            "target_longitude": _centres(target_low, target_step, targets),
        }

    return values


@lift(
    corpus.REGIDDING,
    adapted=True,
    cases={name: Case(values=_regridding_values(name), build=corpus._build_regridding) for name in _DIRECTIONS},
)
def _regridding(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _blocks_fed(direction: str) -> np.ndarray:
    """Return for each target cell, as (row, column), the number of blocks of input cells it takes from.

    The blocks are counted from the top and the left of the input grid (OD-6), and latitude ascends.
    """
    (low, step, cells), (target_low, target_step, targets) = _DIRECTIONS[direction]
    edges = target_low + np.arange(targets + 1) * target_step

    def along(from_start: np.ndarray) -> np.ndarray:
        first = np.floor(np.minimum(from_start[:-1], from_start[1:]) + 1e-6).astype(int)
        last = np.ceil(np.maximum(from_start[:-1], from_start[1:]) - 1e-6).astype(int) - 1
        return last // BLOCK - first // BLOCK + 1

    return np.outer(along((low + cells * step - edges) / step), along((edges - low) / step))


@pytest.mark.parametrize("direction", list(_DIRECTIONS))
def test_regridding_in_blocks(capsys, direction):
    old = _old(_regridding, corpus._pick_regridding, direction)["regridded"]
    case = _regridding_values(direction)()
    (low, step, cells), (target_low, target_step, targets) = _DIRECTIONS[direction]
    source = Grid("EPSG:4326", (low, low + cells * step), (low, low + cells * step), cells, cells)
    high = target_low + targets * target_step
    target = Grid("EPSG:4326", (target_low, high), (target_low, high), targets, targets)
    values = xr.DataArray(
        case["source"][None],
        coords={
            "time": [np.datetime64("2015-01-01", "ns")],
            "latitude": case["source_latitude"],
            "longitude": case["source_longitude"],
        },
        dims=("time", "latitude", "longitude"),
    )
    wanted = Window(target, case["target_longitude"], case["target_latitude"])
    new = grids.average(
        _sampled(values, "rate", "PT1H", grid=source), wanted, smallest_share=1.0, block_cells=BLOCK
    ).values.values[0]
    old = old.values

    assert np.array_equal(np.isnan(old), np.isnan(new))
    difference = np.abs(new - old)
    fed = _blocks_fed(direction)
    for blocks in (1, 2, 4):
        cells_of = (fed == blocks) & np.isfinite(old)
        assert cells_of.any(), f"no cell fed by {blocks} blocks"
        largest = float(difference[cells_of].max())
        with capsys.disabled():
            print(f"\n{direction}, cells fed by {blocks} blocks ({cells_of.sum()}): largest {largest:.3g} mm/h")
        assert largest <= GRID_ABSOLUTE
