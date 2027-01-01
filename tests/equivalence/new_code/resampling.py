"""Table of new code for the resampling system: the preserved methods against the old texts.

Each entry calls the preserved method and puts its result in the form of the old outputs: the
names, attributes and time stamps the old code wrote, which the ledger lists as departures.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.equivalence.red_on_arrival import entry
from hydro_fetch.product.grid import Grid
from hydro_fetch.resampling import legacy
from hydro_fetch.resampling.grids import Window
from hydro_fetch.resampling.periods import INSTANT, nanoseconds, wanted_periods
from hydro_fetch.resampling.reducers import mean
from hydro_fetch.resampling.share import Sampled, in_time

REGRIDDING = "_old_code_to_refactor/hpc/__utils.py:105-134"
DB_ROW = "_old_code_to_refactor/hpc/_db_resampling_to_hourly_and_daily_timesteps.py:30-124"
HA_ROW = "_old_code_to_refactor/hpc/_ha_generate_annual_statistics_netcdfs.py:50-81"
A1 = "_old_code_to_refactor/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py"
A2_ROW = "_old_code_to_refactor/local/a2_create_mrms_vs_gage_csv.py:54-82"
# The preserved methods take the settings of their ledger rows and no value follows from them.
ROWS = {"pair_id": "equivalence", "ledger_version": "equivalence"}


def _sampled(values: xr.DataArray, kind: str, timestep: str, position: str = "interval_start", **facts) -> Sampled:
    unit = {"rate": "mm/h", "amount": "mm"}[kind]
    return Sampled(values, None, None, kind, unit, timestep, position, **facts)


def _totals(values: xr.DataArray, kind: str, timestep: str, new: str, days: tuple) -> xr.DataArray:
    """Return `sum_scaled_up` of `values` over the periods of `new` in the days."""
    given = _sampled(values, kind, timestep)
    parts = [legacy.sum_scaled_up(given, run, timestep=new, **ROWS) for run in wanted_periods(new, days)]
    return in_time(parts).values.compute()


def _days(values: xr.DataArray) -> tuple:
    times = values["time"].values.astype("datetime64[D]")
    return times[0].item(), times[-1].item()


def _grid(data: xr.Dataset) -> Grid:
    edges = []
    for name in ("longitude", "latitude"):
        centres = data[name].values
        half = abs(centres[1] - centres[0]) / 2
        edges.append((centres.min() - half, centres.max() + half))
    return Grid("EPSG:4326", edges[0], edges[1], data.sizes["longitude"], data.sizes["latitude"])


@entry(REGRIDDING)
def _regridding(inputs):
    source, target = inputs["source"], inputs["target"]
    values = source["rainrate"].expand_dims(time=[np.datetime64("2015-01-01", "ns")])
    given = _sampled(values, "rate", "PT1H", grid=_grid(source))
    wanted = Window(_grid(target), target["longitude"].values, target["latitude"].values)
    out = legacy.average_one_area(given, wanted, **ROWS)
    return {"regridded": out.values.isel(time=0, drop=True)}


def _db_attrs(values: xr.DataArray, step: str) -> xr.DataArray:
    values.name = "rainrate"
    values.attrs = {
        "long_name": f"Total {step.title()} Precipitation",
        "short_name": "tot_precip",
        "units": "mm",
        "description": f"Radar total {step} precipitation",
    }
    return values


@entry(DB_ROW)
def _hourly_and_daily(inputs):
    with xr.open_dataset(inputs["argv"][2] + inputs["argv"][1] + ".nc") as data:
        rates = data["rainrate"].load()
    days = _days(rates)
    hourly = _totals(rates, "rate", "PT15M", "PT1H", days)
    # The old daily total multiplies the hourly values by 24 before it takes their mean.
    daily = legacy.mean_present(hourly.values * 24)[np.newaxis]
    coords = {name: hourly[name] for name in ("latitude", "longitude")}
    coords["time"] = np.array([days[0]], dtype="datetime64[ns]")
    daily = xr.DataArray(daily, coords=coords, dims=hourly.dims)
    return {"hourly_total": _db_attrs(hourly, "hourly"), "daily_total": _db_attrs(daily, "daily")}


@entry(HA_ROW)
def _yearly(inputs):
    amounts = inputs["ds_allyrs"]["rainrate"]
    years = sorted(set(pd.DatetimeIndex(amounts["time"].values).year))
    if not inputs["include"]:
        years = [year for year in years if year not in (2012, 2013, 2014)]
    totals = []
    for year in years:
        held = amounts.sel(time=str(year))
        days = (pd.Timestamp(year, 1, 1).date(), pd.Timestamp(year, 12, 31).date())
        totals.append(_totals(held, "amount", "P1D", "P1Y", days))
    # The old years carried the number of the year.
    values = xr.concat(totals, dim="time").assign_coords(time=np.array(years, dtype="int64"))
    values.attrs = {
        "long_name": "Average Yearly Precipitation",
        "short_name": "avg_yearly_precip",
        "units": "mm/year",
        "description": "Radar average yearly precipitation",
    }
    return {"yearly_total": xr.Dataset({"rainrate": values}, attrs=inputs["ds"].attrs)}


def _scaled_series(inputs, timestep: str, hours: int) -> xr.DataArray:
    """Return the old scaling of the mean of a series, stamped as the old test stamps it."""
    series = inputs["ds"]
    stamps = series["time"].values
    start = stamps[0].astype(f"datetime64[{'M' if timestep == 'P1M' else 'D'}]")
    value = legacy.scaled_up(
        np.array([np.nanmean(series["rainrate"].values)]),
        int(nanoseconds(np.array([start]))[0]),
        timestep,
        hours * 3600,
    )
    return xr.DataArray(value, coords={"time": stamps[-1:]}, dims=("time",), name="rainrate")


@entry(f"{A1}:46-50")
def _monthly_depth(inputs):
    days = pd.Timestamp(inputs["ds"]["time"].values[0]).days_in_month
    return {"monthly_total": _scaled_series(inputs, "P1M", days * 24)}


@entry(f"{A1}:51-54")
def _daily_depth(inputs):
    return {"daily_total": _scaled_series(inputs, "P1D", 24)}


def _written(values: xr.DataArray, step: str) -> xr.DataArray:
    values.name = "rainrate"
    values.attrs = {
        "long_name": f"{step} precipitation totals (mm)",
        "short_name": f"{step}_precip_mm",
        "units": "mm",
        "description": f"radar {step} precipitation",
    }
    return values


@entry(f"{A1}:55-86")
def _monthly_and_daily(inputs):
    rates = inputs["mrms"]["rainrate"].sortby("time")
    first, last = _days(rates)
    month = (first.replace(day=1), (pd.Timestamp(last) + pd.offsets.MonthEnd(0)).date())
    monthly = _totals(rates, "rate", "PT1H", "P1M", month)
    # The old months were stamped at their end.
    monthly = monthly.assign_coords(time=pd.DatetimeIndex(monthly["time"].values) + pd.offsets.MonthEnd(0))
    daily = _totals(rates, "rate", "PT1H", "P1D", (first, last))
    return {"monthly_total": _written(monthly, "monthly"), "daily_total": _written(daily, "daily")}


@entry(A2_ROW)
def _quarter_hours(inputs):
    frame = inputs["df"].drop_duplicates().sort_values(["overlapping_gage_id", "time"])
    times, gages, rates = [], [], []
    for gage, rows in frame.groupby("overlapping_gage_id"):
        series = xr.DataArray(
            rows["precip_mm_per_hour"].to_numpy(),
            coords={"time": rows["time"].to_numpy().astype("datetime64[ns]")},
            dims=("time",),
        )
        days = _days(series)
        given = _sampled(series, "rate", "PT1M", INSTANT)
        filled = [legacy.fill_backward(given, run, timestep="PT1M", **ROWS) for run in wanted_periods("PT1M", days)]
        minutes = in_time(filled)
        parts = [mean(minutes, run, timestep="PT15M", smallest_share=0) for run in wanted_periods("PT15M", days)]
        out = in_time(parts).values.compute().dropna("time")
        times.extend(np.datetime_as_string(out["time"].values, unit="s"))
        gages.extend([str(gage)] * out.sizes["time"])
        rates.extend(out.values)
    rates = np.asarray(rates, dtype="float64")
    return {
        "times": np.asarray(times),
        "gage_ids": np.asarray(gages),
        "precip_mm_per_hour": rates,
        "precip_in": rates * 15 / 60 * (1.0 / 25.4),
    }
