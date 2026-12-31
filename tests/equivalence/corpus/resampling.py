"""Equivalence tests of the resampling rows (chunk C3): 7 rows, including defect (a).

Each test declares its legacy item, its preparation, its named cases and its picker. The old text
runs on a fresh build of the case; the picker returns the named outputs in the common form. The
stored values and their check live beside these declarations.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.equivalence.reference_values import Expected

ROOT = Path(__file__).resolve().parents[3]

UTILS = "_old_code_to_refactor/hpc/__utils.py"
DB = "_old_code_to_refactor/hpc/_db_resampling_to_hourly_and_daily_timesteps.py"
HA = "_old_code_to_refactor/hpc/_ha_generate_annual_statistics_netcdfs.py"
A1 = "_old_code_to_refactor/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py"
A2 = "_old_code_to_refactor/local/a2_create_mrms_vs_gage_csv.py"

REGIDDING = f"{UTILS}:105-134"
DB_ROW = f"{DB}:30-124"
HA_ROW = f"{HA}:50-81"
A1_MONTH = f"{A1}:46-50"
A1_DAY = f"{A1}:51-54"
A1_TOTALS = f"{A1}:55-86"
A1_ATTRIBUTES = f"{A1}:36-45"
A2_ROW = f"{A2}:54-82"


def _evidence(path: str, first: int, last: int, capability: str, operation_class: str) -> Evidence:
    return Evidence(
        path=path,
        start_line=first,
        end_line=last,
        segment_digest=label(RULE, cut_range(ROOT, path, first, last)),
        extraction_method="lifted",
        operation_class=operation_class,
        rejected_arms=RejectedArms(capability),
        reference_value=None,
        known_limits=(),
    )


# ---- R1: area-average regridding with a gap in the source ----


def _values_regridding():
    source = np.array(
        [
            [1.0, 2.0, 3.0, 4.0],
            [5.0, 6.0, 7.0, 8.0],
            [9.0, 10.0, 11.0, 12.0],
            [13.0, 14.0, 15.0, 16.0],
        ],
        dtype="float64",
    )
    source[1, 2] = np.nan
    return {
        "source_latitude": np.array([30.25, 30.75, 31.25, 31.75], dtype="float64"),
        "source_longitude": np.array([260.25, 260.75, 261.25, 261.75], dtype="float64"),
        "source": source,
        "target_latitude": np.array([30.5, 31.5], dtype="float64"),
        "target_longitude": np.array([260.5, 261.5], dtype="float64"),
    }


def _values_regridding_outside():
    """A target that reaches past the source, whose missing value stands at the fill threshold."""
    return {
        "source_latitude": np.array([30.25, 30.75, 31.25], dtype="float64"),
        "source_longitude": np.array([260.25, 260.75, 261.25], dtype="float64"),
        "source": np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]], dtype="float64"),
        "target_latitude": np.array([30.5, 31.5, 32.5], dtype="float64"),
        "target_longitude": np.array([260.5, 261.5, 262.5], dtype="float64"),
        "nodata": float(np.float32(3.4028235e38)),
    }


def _build_regridding(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    source = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), values["source"])},
        coords={"latitude": values["source_latitude"], "longitude": values["source_longitude"]},
    )
    if values.get("nodata") is not None:
        source["rainrate"].attrs["_FillValue"] = np.float32(values["nodata"])
    target = xr.Dataset(
        {
            "rainrate": (
                ("latitude", "longitude"),
                np.zeros((len(values["target_latitude"]), len(values["target_longitude"])), dtype="float64"),
            )
        },
        coords={"latitude": values["target_latitude"], "longitude": values["target_longitude"]},
    )
    return {"source": source, "target": target}


@lift(
    REGIDDING,
    adapted=True,
    cases={
        "gaps": Case(values=_values_regridding, build=_build_regridding),
        "outside": Case(values=_values_regridding_outside, build=_build_regridding),
    },
)
def _prepare_regridding(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _hand_worked_regridding(outputs):
    import numpy as np

    expected = np.array([[3.5, np.nan], [11.5, 13.5]], dtype="float64")
    got = np.asarray(outputs["regridded"].values)
    return got.shape == expected.shape and np.allclose(got, expected, equal_nan=True)


def _hand_worked_regridding_outside(outputs):
    """The cells outside the source take the fill value 0; the cells inside keep their average."""
    import numpy as np

    expected = np.array([[3.0, 4.5, 0.0], [7.5, 9.0, 0.0], [0.0, 0.0, 0.0]], dtype="float64")
    got = np.asarray(outputs["regridded"].values)
    return got.shape == expected.shape and np.allclose(got, expected)


def _pick_regridding(namespace):
    import builtins
    import importlib

    importlib.import_module("rioxarray")
    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["spatial_resampling"](loaded["source"], loaded["target"], "latitude", "longitude")
    return {"regridded": result.rainrate}


test_regridding = equivalence(
    _evidence(UTILS, 105, 134, "area-average regridding", "resampling"),
    declaration=_prepare_regridding,
    new=red.new_side(REGIDDING),
    licences={},
    hand_worked=_hand_worked_regridding,
    case="gaps",
)(_pick_regridding)

test_regridding_outside = equivalence(
    _evidence(UTILS, 105, 134, "area-average regridding", "resampling"),
    declaration=_prepare_regridding,
    new=red.new_side(REGIDDING),
    licences={},
    hand_worked=_hand_worked_regridding_outside,
    case="outside",
)(_pick_regridding)


# ---- R2: hourly mean and daily total from sub-hourly rates ----


def _times_db(gap: bool):
    return [
        (pd.Timestamp("2015-01-01 00:00") + pd.Timedelta(minutes=15 * index)).strftime("%Y-%m-%dT%H:%M:%S")
        for index in range(96)
    ]


def _rates_db(gap: bool):
    rows = []
    for index in range(96):
        value = 1.0 + (index // 4)
        if gap and 30 <= index < 46:
            value = np.nan
        rows.append(np.full((2, 2), value, dtype="float64"))
    return np.stack(rows)


def _db_values(gap: bool):
    def values():
        return {"times": _times_db(gap), "rates": _rates_db(gap)}

    return values


def _build_db(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    times = pd.to_datetime(values["times"])
    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rates"])},
        coords={"time": times, "latitude": [30.0, 31.0], "longitude": [260.0, 261.0]},
        attrs={"rainrate_units": "mm/hr", "time_step": "15 minutes", "source": "invented"},
    )
    in_prefix = str(folder / "in_")
    zarr_prefix = str(folder / "zarr_")
    hourly_prefix = str(folder / "hourly_")
    daily_prefix = str(folder / "daily_")
    csv_prefix = str(folder / "perf_")
    dataset.to_netcdf(in_prefix + "20150101.nc")
    return {
        "argv": [
            "script",
            "20150101",
            in_prefix,
            zarr_prefix,
            hourly_prefix,
            daily_prefix,
            csv_prefix,
        ]
    }


@lift(
    DB_ROW,
    adapted=True,
    cases={
        "complete": Case(values=_db_values(False), build=_build_db),
        "gaps": Case(values=_db_values(True), build=_build_db),
    },
)
def _prepare_db(loaded):
    import time
    import types

    import dask
    import xarray as xr

    dask.config.set(scheduler="synchronous")
    return {
        "sys": types.SimpleNamespace(argv=loaded["argv"]),
        "xr": xr,
        "pd": pd,
        "shutil": shutil,
        "time": time,
        "chnk_sz": None,
        "d_perf": {},
        "start_time": 0.0,
    }


def _hand_worked_db_complete(outputs):
    import numpy as np

    hourly = np.asarray(outputs["hourly_total"].values)
    daily = np.asarray(outputs["daily_total"].values)
    expected_hourly = np.arange(1.0, 25.0)
    expected_daily = np.array([expected_hourly.mean() * 24.0])
    return bool(
        hourly.shape[0] == 24
        and np.allclose(hourly[:, 0, 0], expected_hourly)
        and np.allclose(daily[:, 0, 0], expected_daily)
    )


def _hand_worked_db_gaps(outputs):
    import numpy as np

    hourly = np.asarray(outputs["hourly_total"].values)
    daily = np.asarray(outputs["daily_total"].values)
    expected_hourly = np.array(
        [np.nan if hour in (8, 9, 10) else 1.0 + hour for hour in range(24)],
        dtype="float64",
    )
    present = np.array([1.0 + hour for hour in range(24) if hour not in (8, 9, 10)])
    expected_daily = np.array([present.mean() * 24.0])
    ok_hourly = hourly.shape[0] == 24 and bool(np.allclose(hourly[:, 0, 0], expected_hourly, equal_nan=True))
    return ok_hourly and bool(np.allclose(daily[:, 0, 0], expected_daily))


def _pick_db_complete(namespace):
    import xarray as xr

    hourly = xr.open_dataset(namespace["f_out_nc_hrly"]).rainrate.load()
    daily = xr.open_dataset(namespace["f_out_nc_daily"]).rainrate.load()
    return {"hourly_total": hourly, "daily_total": daily}


def _pick_db_gaps(namespace):
    import xarray as xr

    hourly = xr.open_dataset(namespace["f_out_nc_hrly"]).rainrate.load()
    daily = xr.open_dataset(namespace["f_out_nc_daily"]).rainrate.load()
    return {"hourly_total": hourly, "daily_total": daily}


test_db_complete = equivalence(
    _evidence(DB, 30, 124, "hourly and daily time-step resampling", "resampling"),
    declaration=_prepare_db,
    new=red.new_side(DB_ROW),
    licences={},
    hand_worked=_hand_worked_db_complete,
    case="complete",
)(_pick_db_complete)


test_db_gaps = equivalence(
    _evidence(DB, 30, 124, "hourly and daily time-step resampling", "resampling"),
    declaration=_prepare_db,
    new=red.new_side(DB_ROW),
    licences={},
    hand_worked=_hand_worked_db_gaps,
    case="gaps",
)(_pick_db_gaps)


# ---- R3: annual statistics from daily totals ----


def _times_ha():
    stamps = []
    day = pd.Timestamp("2014-12-20")
    end = pd.Timestamp("2016-01-10")
    while day <= end:
        stamps.append(day.strftime("%Y-%m-%dT%H:%M:%S"))
        day += pd.Timedelta(days=1)
    return stamps


def _ha_values(gap: bool):
    def values():
        times = _times_ha()
        rates = np.empty((len(times), 2, 2), dtype="float64")
        for index, stamp in enumerate(times):
            day = pd.Timestamp(stamp)
            value = 1.0 + float(day.dayofyear % 10) + 0.01 * float(day.month)
            if gap and day.year == 2015 and 100 <= day.dayofyear <= 130:
                value = np.nan
            rates[index, :, :] = value
        return {"times": times, "rates": rates, "include": False}

    return values


def _build_ha(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    times = pd.to_datetime(values["times"])
    allyrs = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rates"])},
        coords={"time": times, "latitude": [30.0, 31.0], "longitude": [260.0, 261.0]},
    )
    ds = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rates"])},
        coords={"time": times, "latitude": [30.0, 31.0], "longitude": [260.0, 261.0]},
        attrs={"source": "invented"},
    )
    return {"ds_allyrs": allyrs, "ds": ds, "include": values["include"]}


@lift(
    HA_ROW,
    adapted=True,
    cases={
        "complete": Case(values=_ha_values(False), build=_build_ha),
        "gaps": Case(values=_ha_values(True), build=_build_ha),
    },
)
def _prepare_ha(loaded):
    import dask

    dask.config.set(scheduler="synchronous")
    return {
        "ds_allyrs": loaded["ds_allyrs"],
        "ds": loaded["ds"],
        "pd": pd,
        "chnk_lon": 2,
        "chnk_lat": 2,
        "include_2012_2013_and_2014": loaded["include"],
    }


def _hand_worked_ha_complete(outputs):
    import numpy as np

    result = outputs["yearly_total"]
    values = np.asarray(result.rainrate.values)
    years = [int(year) for year in result.time.values]
    times = pd.to_datetime(_times_ha())
    rates = np.array([1.0 + float(day.dayofyear % 10) + 0.01 * float(day.month) for day in times])
    expected = []
    for year in (2015, 2016):
        mask = np.array([day.year == year for day in times])
        mean = rates[mask].mean()
        days = 366 if year % 4 == 0 else 365
        expected.append(mean * days)
    return years == [2015, 2016] and bool(np.allclose(values[:, 0, 0], np.array(expected)))


def _hand_worked_ha_gaps(outputs):
    import numpy as np

    result = outputs["yearly_total"]
    values = np.asarray(result.rainrate.values)
    years = [int(year) for year in result.time.values]
    times = pd.to_datetime(_times_ha())
    rates = []
    for day in times:
        value = 1.0 + float(day.dayofyear % 10) + 0.01 * float(day.month)
        if day.year == 2015 and 100 <= day.dayofyear <= 130:
            value = np.nan
        rates.append(value)
    rates = np.array(rates)
    expected = []
    for year in (2015, 2016):
        mask = np.array([day.year == year for day in times])
        present = rates[mask]
        mean = np.nanmean(present)
        days = 366 if year % 4 == 0 else 365
        expected.append(mean * days)
    return years == [2015, 2016] and bool(np.allclose(values[:, 0, 0], np.array(expected)))


def _pick_ha_complete(namespace):
    return {"yearly_total": namespace["ds_yearly"]}


def _pick_ha_gaps(namespace):
    return {"yearly_total": namespace["ds_yearly"]}


test_ha_complete = equivalence(
    _evidence(HA, 50, 81, "annual time-step resampling", "resampling"),
    declaration=_prepare_ha,
    new=red.new_side(HA_ROW),
    licences={},
    hand_worked=_hand_worked_ha_complete,
    case="complete",
)(_pick_ha_complete)


test_ha_gaps = equivalence(
    _evidence(HA, 50, 81, "annual time-step resampling", "resampling"),
    declaration=_prepare_ha,
    new=red.new_side(HA_ROW),
    licences={},
    hand_worked=_hand_worked_ha_gaps,
    case="gaps",
)(_pick_ha_gaps)


# ---- R4: monthly total from monthly mean hourly rate ----


def _a1_month_values(gap: bool):
    def values():
        stamps = [
            (pd.Timestamp("2015-01-01 00:00") + pd.Timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M:%S")
            for hour in range(744)
        ]
        rates = np.array([1.0 + 0.001 * hour for hour in np.arange(1.0, 745.0)], dtype="float64")
        if gap:
            rates[::7] = np.nan
        return {"times": stamps, "rates": rates}

    return values


def _build_a1_month(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time",), values["rates"])},
        coords={"time": pd.to_datetime(values["times"]).astype("datetime64[ns]")},
    )
    return {"ds": dataset}


def _a1_month_february_values():
    def values():
        stamps = [
            (pd.Timestamp("2015-02-01 00:00") + pd.Timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M:%S")
            for hour in range(672)
        ]
        rates = np.array([1.0 + 0.001 * hour for hour in np.arange(1.0, 673.0)], dtype="float64")
        return {"times": stamps, "rates": rates}

    return values


@lift(
    A1_MONTH,
    adapted=True,
    cases={
        "complete": Case(values=_a1_month_values(False), build=_build_a1_month),
        "gaps": Case(values=_a1_month_values(True), build=_build_a1_month),
        "february": Case(values=_a1_month_february_values(), build=_build_a1_month),
    },
)
def _prepare_a1_month(loaded):
    return {"pd": pd}, {"builtins._hydro_fetch_case": loaded}


def _hand_worked_a1_month_complete(outputs):
    import numpy as np

    rates = np.array([1.0 + 0.001 * hour for hour in np.arange(1.0, 745.0)])
    expected = np.array([rates.mean() * 31.0 * 24.0])
    return bool(np.allclose(np.asarray(outputs["monthly_total"].values), expected, rtol=1e-12))


def _hand_worked_a1_month_gaps(outputs):
    import numpy as np

    rates = np.array([1.0 + 0.001 * hour for hour in np.arange(1.0, 745.0)])
    rates[::7] = np.nan
    expected = np.array([np.nanmean(rates) * 31.0 * 24.0])
    return bool(np.allclose(np.asarray(outputs["monthly_total"].values), expected, rtol=1e-12))


def _hand_worked_a1_month_february(outputs):
    """February 2015 holds 28 days, so the mean rate is multiplied by 28 * 24."""
    import numpy as np

    rates = np.array([1.0 + 0.001 * hour for hour in np.arange(1.0, 673.0)])
    expected = np.array([rates.mean() * 28.0 * 24.0])
    return bool(np.allclose(np.asarray(outputs["monthly_total"].values), expected, rtol=1e-12))


def _pick_a1_month_complete(namespace):
    import builtins

    import numpy as np
    import xarray as xr

    ds = vars(builtins)["_hydro_fetch_case"]["ds"]
    reduced = xr.Dataset(
        {"rainrate": (("time",), np.array([np.nanmean(ds.rainrate.values)], dtype="float64"))},
        coords={"time": ds.time.values[-1:]},
    )
    result = namespace["convert_mm_per_hr_to_mm_per_month"](reduced)
    return {"monthly_total": result.rainrate}


def _pick_a1_month_gaps(namespace):
    import builtins

    import numpy as np
    import xarray as xr

    ds = vars(builtins)["_hydro_fetch_case"]["ds"]
    reduced = xr.Dataset(
        {"rainrate": (("time",), np.array([np.nanmean(ds.rainrate.values)], dtype="float64"))},
        coords={"time": ds.time.values[-1:]},
    )
    result = namespace["convert_mm_per_hr_to_mm_per_month"](reduced)
    return {"monthly_total": result.rainrate}


test_a1_month_complete = equivalence(
    _evidence(A1, 46, 50, "monthly depth total", "elementwise"),
    declaration=_prepare_a1_month,
    new=red.new_side(A1_MONTH),
    licences={},
    hand_worked=_hand_worked_a1_month_complete,
    case="complete",
)(_pick_a1_month_complete)


test_a1_month_gaps = equivalence(
    _evidence(A1, 46, 50, "monthly depth total", "elementwise"),
    declaration=_prepare_a1_month,
    new=red.new_side(A1_MONTH),
    licences={},
    hand_worked=_hand_worked_a1_month_gaps,
    case="gaps",
)(_pick_a1_month_gaps)

test_a1_month_february = equivalence(
    _evidence(A1, 46, 50, "monthly depth total", "elementwise"),
    declaration=_prepare_a1_month,
    new=red.new_side(A1_MONTH),
    licences={},
    hand_worked=_hand_worked_a1_month_february,
    case="february",
)(_pick_a1_month_complete)


# ---- R5: daily total from daily mean hourly rate ----


def _a1_day_values(gap: bool):
    def values():
        stamps = [
            (pd.Timestamp("2015-01-01 00:00") + pd.Timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M:%S")
            for hour in range(24)
        ]
        rates = np.array([1.0 + 0.01 * hour for hour in np.arange(1.0, 25.0)], dtype="float64")
        if gap:
            rates[::5] = np.nan
        return {"times": stamps, "rates": rates}

    return values


def _build_a1_day(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time",), values["rates"])},
        coords={"time": pd.to_datetime(values["times"]).astype("datetime64[ns]")},
    )
    return {"ds": dataset}


@lift(
    A1_DAY,
    cases={
        "complete": Case(values=_a1_day_values(False), build=_build_a1_day),
        "gaps": Case(values=_a1_day_values(True), build=_build_a1_day),
    },
)
def _prepare_a1_day(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_a1_day_complete(namespace):
    import builtins

    import numpy as np
    import xarray as xr

    ds = vars(builtins)["_hydro_fetch_case"]["ds"]
    reduced = xr.Dataset(
        {"rainrate": (("time",), np.array([np.nanmean(ds.rainrate.values)], dtype="float64"))},
        coords={"time": ds.time.values[-1:]},
    )
    result = namespace["convert_mm_per_hr_to_mm_per_day"](reduced)
    return {"daily_total": result.rainrate}


def _pick_a1_day_gaps(namespace):
    import builtins

    import numpy as np
    import xarray as xr

    ds = vars(builtins)["_hydro_fetch_case"]["ds"]
    reduced = xr.Dataset(
        {"rainrate": (("time",), np.array([np.nanmean(ds.rainrate.values)], dtype="float64"))},
        coords={"time": ds.time.values[-1:]},
    )
    result = namespace["convert_mm_per_hr_to_mm_per_day"](reduced)
    return {"daily_total": result.rainrate}


test_a1_day_complete = equivalence(
    _evidence(A1, 51, 54, "daily depth total", "elementwise"),
    declaration=_prepare_a1_day,
    new=red.new_side(A1_DAY),
    licences={},
    case="complete",
)(_pick_a1_day_complete)


test_a1_day_gaps = equivalence(
    _evidence(A1, 51, 54, "daily depth total", "elementwise"),
    declaration=_prepare_a1_day,
    new=red.new_side(A1_DAY),
    licences={},
    case="gaps",
)(_pick_a1_day_gaps)


# ---- R6: monthly and daily totals written from hourly rates ----


def _a1_totals_values(gap: bool):
    def values():
        stamps = []
        rows = []
        for hour in range(48):
            stamps.append((pd.Timestamp("2015-01-01 00:00") + pd.Timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M:%S"))
            value = 1.0 + 0.1 * hour
            if gap and hour in (3, 4, 5, 27, 28):
                value = np.nan
            rows.append(np.full((2, 2), value, dtype="float64"))
        return {"times": stamps, "rates": np.stack(rows)}

    return values


def _build_a1_totals(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rates"])},
        coords={
            "time": pd.to_datetime(values["times"]),
            "latitude": [30.0, 31.0],
            "longitude": [260.0, 261.0],
        },
        attrs={"source": "invented"},
    )
    return {
        "mrms": dataset,
        "f_nc_1M_atgages": str(folder / "monthly.nc"),
        "f_nc_24h_atgages": str(folder / "daily.nc"),
        "f_nc_atgages": str(folder / "all.nc"),
    }


@lift(
    A1_TOTALS,
    supporting=(A1_ATTRIBUTES, A1_MONTH, A1_DAY),
    adapted=True,
    cases={
        "complete": Case(values=_a1_totals_values(False), build=_build_a1_totals),
        "gaps": Case(values=_a1_totals_values(True), build=_build_a1_totals),
    },
)
def _prepare_a1_totals(loaded):
    import time

    return {
        "mrms": loaded["mrms"],
        "f_nc_1M_atgages": loaded["f_nc_1M_atgages"],
        "f_nc_24h_atgages": loaded["f_nc_24h_atgages"],
        "f_nc_atgages": loaded["f_nc_atgages"],
        "time": time,
        "pd": pd,
    }


def _hand_worked_a1_totals_complete(outputs):
    import numpy as np

    monthly = np.asarray(outputs["monthly_total"].values)
    daily = np.asarray(outputs["daily_total"].values)
    values = np.array([1.0 + 0.1 * hour for hour in range(48)])
    expected_monthly = values.mean() * 31.0 * 24.0
    expected_daily = np.array([values[:24].mean() * 24.0, values[24:].mean() * 24.0])
    return bool(
        np.allclose(monthly[:, 0, 0], np.array([expected_monthly])) and np.allclose(daily[:, 0, 0], expected_daily)
    )


def _hand_worked_a1_totals_gaps(outputs):
    import numpy as np

    monthly = np.asarray(outputs["monthly_total"].values)
    daily = np.asarray(outputs["daily_total"].values)
    values = np.array([1.0 + 0.1 * hour for hour in range(48)])
    for hour in (3, 4, 5, 27, 28):
        values[hour] = np.nan
    expected_monthly = np.nanmean(values) * 31.0 * 24.0
    expected_daily = np.array([np.nanmean(values[:24]) * 24.0, np.nanmean(values[24:]) * 24.0])
    return bool(
        np.allclose(monthly[:, 0, 0], np.array([expected_monthly])) and np.allclose(daily[:, 0, 0], expected_daily)
    )


def _pick_a1_totals_complete(namespace):
    import xarray as xr

    monthly = xr.open_dataset(namespace["f_nc_1M_atgages"]).rainrate.load()
    daily = xr.open_dataset(namespace["f_nc_24h_atgages"]).rainrate.load()
    return {"monthly_total": monthly, "daily_total": daily}


def _pick_a1_totals_gaps(namespace):
    import xarray as xr

    monthly = xr.open_dataset(namespace["f_nc_1M_atgages"]).rainrate.load()
    daily = xr.open_dataset(namespace["f_nc_24h_atgages"]).rainrate.load()
    return {"monthly_total": monthly, "daily_total": daily}


test_a1_totals_complete = equivalence(
    _evidence(A1, 55, 86, "monthly and daily totals", "resampling"),
    declaration=_prepare_a1_totals,
    new=red.new_side(A1_TOTALS),
    licences={},
    hand_worked=_hand_worked_a1_totals_complete,
    case="complete",
)(_pick_a1_totals_complete)


test_a1_totals_gaps = equivalence(
    _evidence(A1, 55, 86, "monthly and daily totals", "resampling"),
    declaration=_prepare_a1_totals,
    new=red.new_side(A1_TOTALS),
    licences={},
    hand_worked=_hand_worked_a1_totals_gaps,
    case="gaps",
)(_pick_a1_totals_gaps)


# ---- R7: convert gage tables to a proceeding 15-minute series ----


def _convert_15min_values():
    times = [
        "2015-01-01T00:00:00",
        "2015-01-01T00:02:00",
        "2015-01-01T00:02:00",
        "2015-01-01T00:16:00",
        "2015-01-01T00:17:00",
        "2015-01-01T00:31:00",
    ]
    return {
        "gage_ids": ["A", "A", "A", "A", "A", "A"],
        "times": times,
        "rates": np.array([12.0, 6.0, 6.0, 4.0, 8.0, 2.0], dtype="float64"),
        "lats": np.array([36.0] * 6, dtype="float64"),
        "lons": np.array([-76.0] * 6, dtype="float64"),
    }


def _build_convert_15min(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import pandas as pd

    frame = pd.DataFrame(
        {
            "overlapping_gage_id": values["gage_ids"],
            "time": pd.to_datetime(values["times"]),
            "precip_mm_per_hour": values["rates"],
            "gage_lat": values["lats"],
            "gage_lon": values["lons"],
        }
    )
    return {"df": frame}


@lift(
    A2_ROW,
    adapted=True,
    cases={"default": Case(values=_convert_15min_values, build=_build_convert_15min)},
)
def _prepare_convert_15min(loaded):
    return {"inches_per_mm": 1.0 / 25.4}, {"builtins._hydro_fetch_case": loaded}


def _hand_worked_convert_15min(outputs):
    import numpy as np

    expected = np.array([4.8, 8.0 / 3.0, 2.0]) * 0.25 / 25.4
    times = [str(item) for item in outputs["times"]]
    return bool(
        np.allclose(np.asarray(outputs["precip_in"], dtype="float64"), expected)
        and times
        == [
            "2015-01-01T00:00:00",
            "2015-01-01T00:15:00",
            "2015-01-01T00:30:00",
        ]
    )


def _pick_convert_15min(namespace):
    import builtins

    frame = namespace["convert_to_15min"](vars(builtins)["_hydro_fetch_case"]["df"])
    times = frame.index.get_level_values("time")
    return {
        "times": np.asarray([stamp.strftime("%Y-%m-%dT%H:%M:%S") for stamp in times]),
        "gage_ids": np.asarray([str(value) for value in frame.index.get_level_values("overlapping_gage_id")]),
        "precip_mm_per_hour": np.asarray(frame["precip_mm_per_hour"].to_numpy(), dtype="float64"),
        "precip_in": np.asarray(frame["precip_in"].to_numpy(), dtype="float64"),
    }


test_convert_15min = equivalence(
    _evidence(A2, 54, 82, "proceeding 15-minute gage table", "resampling"),
    declaration=_prepare_convert_15min,
    new=red.new_side(A2_ROW),
    licences={},
    hand_worked=_hand_worked_convert_15min,
)(_pick_convert_15min)


EXPECTED: list[Expected] = (
    [Expected(_prepare_regridding, _pick_regridding, "gaps", side) for side in ("old", "today")]
    + [Expected(_prepare_regridding, _pick_regridding, "outside", side) for side in ("old", "today")]
    + [
        Expected(_prepare_db, pick, case, side)
        for case, pick in (("complete", _pick_db_complete), ("gaps", _pick_db_gaps))
        for side in ("old", "today")
    ]
    + [
        Expected(_prepare_ha, pick, case, side)
        for case, pick in (("complete", _pick_ha_complete), ("gaps", _pick_ha_gaps))
        for side in ("old", "today")
    ]
    + [
        Expected(_prepare_a1_month, pick, case, side)
        for case, pick in (
            ("complete", _pick_a1_month_complete),
            ("gaps", _pick_a1_month_gaps),
            ("february", _pick_a1_month_complete),
        )
        for side in ("old", "today")
    ]
    + [
        Expected(_prepare_a1_day, pick, case, side)
        for case, pick in (("complete", _pick_a1_day_complete), ("gaps", _pick_a1_day_gaps))
        for side in ("old", "today")
    ]
    + [
        Expected(_prepare_a1_totals, pick, case, side)
        for case, pick in (
            ("complete", _pick_a1_totals_complete),
            ("gaps", _pick_a1_totals_gaps),
        )
        for side in ("old", "today")
    ]
    + [Expected(_prepare_convert_15min, _pick_convert_15min, "default", side) for side in ("old", "today")]
)
