"""The equivalence tests of the normalization rows: the old text against today's new code.

The 15 scope-in rows of the normalization system are declared here. Each test declares one
legacy item, its supporting ranges, its named cases and its picker; the old side runs the stored
text (or its adapted copy where today's libraries need one) and the new side is looked up in
``tests/equivalence/new_code/normalization.py``. The stored old and today values, the licences
and the reach reasons stand beside these tests.
"""

from __future__ import annotations

import gc
import gzip
import json
import os
import shutil
import struct
import sys
import time
import types
import urllib.request
from glob import glob
from pathlib import Path

import cfgrib
import geopandas as gp
import numpy as np
import pandas as pd
import pytz
import xarray as xr
from scipy import stats

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import Clean
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from tests.equivalence.stand_ins import network_refused  # noqa: F401 - autouse network refusal fixture

ROOT = Path(__file__).resolve().parents[3]

LEGACY = "_old_code_to_refactor"
A2 = f"{LEGACY}/local/a2_create_mrms_vs_gage_csv.py"
A1 = f"{LEGACY}/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py"
NCEI = f"{LEGACY}/from_multidriver_swg/_c_gen_ncei_hrly_and_daily_data.py"
WSHED = f"{LEGACY}/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py"
DWLD = f"{LEGACY}/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py"
UTILS = f"{LEGACY}/hpc/__utils.py"
CMBN = f"{LEGACY}/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"


def _evidence(path: str, first: int, last: int, capability: str, operation_class: str = "elementwise") -> Evidence:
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


# ---------------------------------------------------------------------------
# local/a2_create_mrms_vs_gage_csv.py:35-40 -- assign_tz
# ---------------------------------------------------------------------------

A2_ASSIGN_KEY = f"{A2}:35-40"


def _a2_assign_values():
    return {"times": np.array(["2020-01-01T00:00:00", "2020-03-08T07:15:00"], dtype="datetime64[s]")}


def _a2_assign_build(values, folder):
    return {"df": pd.DataFrame({"time": list(values["times"])})}


@lift(A2_ASSIGN_KEY, cases={"default": Case(values=_a2_assign_values, build=_a2_assign_build)})
def a2_assign_prepare(loaded):
    return {"pd": pd}, {"builtins.__equivalence_case_inputs__": loaded}


def a2_assign_pick(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {
            "df": pd.DataFrame(
                {"time": np.array(["2020-01-01T00:00:00", "2020-03-08T07:15:00"], dtype="datetime64[s]")}
            )
        }
    result = namespace["assign_tz"](built["df"])
    return {"time": result.time.values.astype("datetime64[s]")}


test_a2_assign_tz = equivalence(
    _evidence(A2, 35, 40, "assign UTC timezone"),
    declaration=a2_assign_prepare,
    new=red.new_side(A2_ASSIGN_KEY),
    case="default",
    hand_worked={
        "time": lambda value: (
            list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T00:00:00", "2020-03-08T07:15:00"]
        )
    },
)(a2_assign_pick)

# ---------------------------------------------------------------------------
# local/a2_create_mrms_vs_gage_csv.py:41-43 -- the UTC labelling applied to both tables
# ---------------------------------------------------------------------------

A2_APPLY_KEY = f"{A2}:41-43"


def _a2_apply_values():
    return {
        "mrms_times": np.array(["2020-01-01T00:00:00", "2020-01-01T00:05:00"], dtype="datetime64[s]"),
        "ref_times": np.array(["2020-01-02T12:00:00"], dtype="datetime64[s]"),
    }


def _a2_apply_build(values, folder):
    return {
        "mrms": pd.DataFrame({"time": list(values["mrms_times"])}),
        "ref": pd.DataFrame({"time": list(values["ref_times"])}),
    }


@lift(
    A2_APPLY_KEY,
    supporting=(f"{A2}:35-40",),
    cases={"default": Case(values=_a2_apply_values, build=_a2_apply_build)},
)
def a2_apply_prepare(loaded):
    return {"pd": pd, "df_mrms_long": loaded["mrms"], "df_ref_long": loaded["ref"]}, {}


def a2_apply_pick(namespace):
    return {
        "mrms_time": namespace["df_mrms_long"].time.values.astype("datetime64[s]"),
        "ref_time": namespace["df_ref_long"].time.values.astype("datetime64[s]"),
    }


test_a2_apply_tz_to_to_both_tables = equivalence(
    _evidence(A2, 41, 43, "apply UTC timezone to both gridded tables"),
    declaration=a2_apply_prepare,
    new=red.new_side(A2_APPLY_KEY),
    case="default",
    hand_worked={
        "mrms_time": lambda value: (
            list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T00:00:00", "2020-01-01T00:05:00"]
        ),
        "ref_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-02T12:00:00"],
    },
)(a2_apply_pick)

# ---------------------------------------------------------------------------
# local/a2_create_mrms_vs_gage_csv.py:44-53 -- load gage events, refuse non-UTC, reshape wide to long
# ---------------------------------------------------------------------------

A2_EVENTS_KEY = f"{A2}:44-53"


def _a2_events_values():
    return {
        "gage_ids": np.array(["GAGE1", "GAGE2"], dtype=str),
        "event_time": np.array(["2020-01-01T00:00:00+00:00", "2020-01-01T00:05:00+00:00"], dtype=str),
        "event_id": np.array([10, 11], dtype="i8"),
        "rainfall": np.array([[0.1, 0.2], [0.3, 0.4]], dtype="f8"),
    }


def _a2_events_build(values, folder):
    events = pd.DataFrame(
        {
            "Time": list(values["event_time"]),
            "event_id": list(values["event_id"]),
            "GAGE1": list(values["rainfall"][:, 0]),
            "GAGE2": list(values["rainfall"][:, 1]),
        }
    )
    path = folder / "events.csv"
    events.to_csv(path, index=False)
    return {
        "fl_events": str(path),
        "df_mrms_long": pd.DataFrame({"overlapping_gage_id": list(values["gage_ids"])}),
    }


@lift(A2_EVENTS_KEY, cases={"default": Case(values=_a2_events_values, build=_a2_events_build)}, adapted=True)
def a2_events_prepare(loaded):
    return {
        "pd": pd,
        "pytz": pytz,
        "sys": sys,
        "fl_events": loaded["fl_events"],
        "df_mrms_long": loaded["df_mrms_long"],
    }, {}


def a2_events_pick(namespace):
    long = namespace["df_events_long"]
    return {
        "gage_ids": np.asarray(namespace["gage_ids"], dtype=str),
        "event_time": long["Time"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy().astype("datetime64[s]"),
        "event_id": long["event_id"].to_numpy().astype("i8"),
        "gage_id": long["gage_id"].to_numpy(dtype=str),
        "gage_rainfall": long["gage_rainfall"].to_numpy().astype("f8"),
    }


test_a2_load_gage_events = equivalence(
    _evidence(A2, 44, 53, "load gage events and reshape to long form"),
    declaration=a2_events_prepare,
    new=red.new_side(A2_EVENTS_KEY),
    case="default",
    hand_worked={
        "gage_ids": lambda value: list(value) == ["GAGE1", "GAGE2"],
        "event_time": lambda value: (
            list(value.astype("datetime64[s]").astype(str))
            == ["2020-01-01T00:00:00", "2020-01-01T00:05:00", "2020-01-01T00:00:00", "2020-01-01T00:05:00"]
        ),
        "event_id": lambda value: list(value) == [10, 11, 10, 11],
        "gage_id": lambda value: list(value) == ["GAGE1", "GAGE1", "GAGE2", "GAGE2"],
        "gage_rainfall": lambda value: list(value) == [0.1, 0.3, 0.2, 0.4],
    },
)(a2_events_pick)

# ---------------------------------------------------------------------------
# local/a1_created_daily_and_monthly_local_mrms_netcdfs.py:11-35 -- concatenate, drop attrs and vars
# ---------------------------------------------------------------------------

A1_ATTRS_KEY = f"{A1}:11-35"
A1_ATTR_DROP = (
    "source",
    "warnings",
    "missing_timesteps_filled_with_NA_values",
    "coordinates_adjusted_to_conform_to_modern_grid",
    "previous_latitude_values_on_grid_centers",
    "previous_longitude_values_on_grid_centers",
    "mean_latitude_shift_in_translation_to_modern_grid (most recent minus previous, so positive means the most recent grid was more north)",
    "mean_longitude_shift_in_translation_to_modern_grid (most recent minus previous, so positive means the most recent grid was more east)",
)


def _a1_values(full: bool):
    return {"numbers": np.array([0, 1], dtype="i8"), "full": full}


def _a1_build(values, folder):
    files = []
    for number in values["numbers"]:
        time = np.datetime64("2020-01-01", "D") + np.timedelta64(int(number), "D")
        coords = {
            "time": [time],
            "lat": np.array([10.0, 20.0], dtype="f8"),
            "lon": np.array([-80.0, -70.0], dtype="f8"),
        }
        attrs = {"keep": "kept"}
        if bool(values["full"]):
            coords["step"] = ("time", np.array([0.0], dtype="f8"))
            coords["heightAboveSea"] = ("time", np.array([0.0], dtype="f8"))
            coords["valid_time"] = ("time", [time])
            attrs.update(
                {
                    "source": "s",
                    "warnings": "w",
                    "missing_timesteps_filled_with_NA_values": "x",
                    "coordinates_adjusted_to_conform_to_modern_grid": "x",
                    "previous_latitude_values_on_grid_centers": "x",
                    "previous_longitude_values_on_grid_centers": "x",
                    "mean_latitude_shift_in_translation_to_modern_grid (most recent minus previous, so positive means the most recent grid was more north)": "x",
                    "mean_longitude_shift_in_translation_to_modern_grid (most recent minus previous, so positive means the most recent grid was more east)": "x",
                }
            )
        ds = xr.Dataset(
            {"rain": (("time", "lat", "lon"), np.full((1, 2, 2), float(number), dtype="f8"))},
            coords=coords,
            attrs=attrs,
        )
        path = folder / f"part{number}.nc"
        ds.to_netcdf(path)
        files.append(str(path))
    return {"files": files}


@lift(
    A1_ATTRS_KEY,
    cases={
        "present": Case(values=lambda: _a1_values(True), build=_a1_build),
        "absent": Case(values=lambda: _a1_values(False), build=_a1_build),
    },
)
def a1_prepare(loaded):
    return {"f_ncs_fullres": loaded["files"], "xr": xr}, {}


def a1_pick_present(namespace):
    loaded = namespace["mrms"].load()
    return {
        "mrms": xr.Dataset(
            {name: loaded[name].copy(deep=False) for name in loaded.data_vars},
            coords={name: loaded.coords[name].copy(deep=False) for name in loaded.coords},
            attrs=dict(loaded.attrs),
        )
    }


def a1_pick_absent(namespace):
    loaded = namespace["mrms"].load()
    return {
        "mrms": xr.Dataset(
            {name: loaded[name].copy(deep=False) for name in loaded.data_vars},
            coords={name: loaded.coords[name].copy(deep=False) for name in loaded.coords},
            attrs=dict(loaded.attrs),
        )
    }


_hand_a1 = {
    "mrms": lambda value: (
        dict(value.attrs) == {"keep": "kept"}
        and {str(name) for name in value.coords} == {"time", "lat", "lon"}
        and list(value["rain"].values.ravel()) == [0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0]
    )
}

test_a1_concatenate_present = equivalence(
    _evidence(A1, 11, 35, "concatenate files on time and drop stale attributes and variables"),
    declaration=a1_prepare,
    new=red.new_side(A1_ATTRS_KEY),
    case="present",
    hand_worked=_hand_a1,
)(a1_pick_present)

test_a1_concatenate_absent = equivalence(
    _evidence(A1, 11, 35, "concatenate files on time and drop stale attributes and variables"),
    declaration=a1_prepare,
    new=red.new_side(A1_ATTRS_KEY),
    case="absent",
    hand_worked=_hand_a1,
)(a1_pick_absent)

# ---------------------------------------------------------------------------
# _c_gen_ncei_hrly_and_daily_data.py:101-107 -- select, rename and filter stations
# ---------------------------------------------------------------------------

NCEI_KEY = f"{NCEI}:101-107"


def _ncei_values():
    return {
        "daily_station": np.array(["A", "A", "B", "B", "C"], dtype=str),
        "daily_name": np.array(["Alpha", "Alpha", "Beta", "Beta", "Gamma"], dtype=str),
        "daily_lat": np.array([40.0, 40.0, 41.0, 41.0, 42.0], dtype="f8"),
        "daily_lon": np.array([-75.0, -75.0, -76.0, -76.0, -77.0], dtype="f8"),
        "daily_date": np.array(
            [
                "2000-01-01",
                "2011-01-01",
                "2000-01-01",
                "2025-01-01",
                "2005-01-01",
            ],
            dtype="datetime64[s]",
        ),
        "daily_prcp": np.array([1.0, 2.0, 3.0, 4.0, 5.0], dtype="f8"),
        "daily_extra": np.array([9, 9, 9, 9, 9], dtype="i8"),
        "hourly_station": np.array(["A", "A", "B", "B", "C"], dtype=str),
        "hourly_station_name": np.array(["Alpha", "Alpha", "Beta", "Beta", "Gamma"], dtype=str),
        "hourly_lat": np.array([40.0, 40.0, 41.0, 41.0, 42.0], dtype="f8"),
        "hourly_lon": np.array([-75.0, -75.0, -76.0, -76.0, -77.0], dtype="f8"),
        "hourly_date": np.array(
            [
                "2000-01-01",
                "2011-01-01",
                "2000-01-01",
                "2025-01-01",
                "2005-01-01",
            ],
            dtype="datetime64[s]",
        ),
        "hourly_hpcp": np.array([0.5, 0.6, 0.7, 0.8, 0.9], dtype="f8"),
        "hourly_extra": np.array([8, 8, 8, 8, 8], dtype="i8"),
        "min_record_length": 9,
    }


def _ncei_build(values, folder):
    daily = pd.DataFrame(
        {
            "STATION": list(values["daily_station"]),
            "NAME": list(values["daily_name"]),
            "LATITUDE": list(values["daily_lat"]),
            "LONGITUDE": list(values["daily_lon"]),
            "DATE": np.asarray(values["daily_date"]),
            "PRCP": list(values["daily_prcp"]),
            "EXTRA": list(values["daily_extra"]),
        }
    )
    hourly = pd.DataFrame(
        {
            "STATION": list(values["hourly_station"]),
            "STATION_NAME": list(values["hourly_station_name"]),
            "LATITUDE": list(values["hourly_lat"]),
            "LONGITUDE": list(values["hourly_lon"]),
            "DATE": np.asarray(values["hourly_date"]),
            "HPCP": list(values["hourly_hpcp"]),
            "EXTRA": list(values["hourly_extra"]),
        }
    )
    return {"df_daily": daily, "df_hrlyprcp": hourly, "min_record_length": int(values["min_record_length"])}


@lift(
    NCEI_KEY,
    supporting=(f"{NCEI}:36-45", f"{NCEI}:46-50"),
    cases={"default": Case(values=_ncei_values, build=_ncei_build)},
)
def ncei_prepare(loaded):
    return {
        "df_daily": loaded["df_daily"],
        "df_hrlyprcp": loaded["df_hrlyprcp"],
        "min_record_length": loaded["min_record_length"],
    }, {}


def ncei_pick(namespace):
    daily = namespace["df_daily"]
    hourly = namespace["df_hrlyprcp"]
    return {
        "daily_station": daily["STATION"].to_numpy(dtype=str),
        "daily_prcp": daily["PRCP"].to_numpy().astype("f8"),
        "daily_date": daily["DATE"].to_numpy().astype("datetime64[s]"),
        "hourly_station": hourly["STATION"].to_numpy(dtype=str),
        "hourly_name": hourly["NAME"].to_numpy(dtype=str),
        "hourly_prcp": hourly["PRCP"].to_numpy().astype("f8"),
        "hourly_date": hourly["DATE"].to_numpy().astype("datetime64[s]"),
    }


test_ncei_select_and_filter = equivalence(
    _evidence(NCEI, 101, 107, "select columns, rename and filter stations by record length", "reduction"),
    declaration=ncei_prepare,
    new=red.new_side(NCEI_KEY),
    case="default",
    hand_worked={
        "daily_station": lambda value: list(value) == ["A", "A", "B", "B"],
        "daily_prcp": lambda value: list(value) == [1.0, 2.0, 3.0, 4.0],
        "hourly_station": lambda value: list(value) == ["A", "A", "B", "B"],
        "hourly_name": lambda value: list(value) == ["Alpha", "Alpha", "Beta", "Beta"],
        "hourly_prcp": lambda value: list(value) == [0.5, 0.6, 0.7, 0.8],
    },
)(ncei_pick)

# ---------------------------------------------------------------------------
# _b_gen_wshed-precip-tseries-from-mrms.py:139-143 -- shift longitude to signed degrees
# ---------------------------------------------------------------------------

WSHED_SHIFT_KEY = f"{WSHED}:139-143"


def _wshed_shift_unsigned_values():
    return {
        "longitude": np.array([190.0, 250.0, 359.0], dtype="f8"),
        "latitude": np.array([30.0, 40.0], dtype="f8"),
        "rain": np.arange(6, dtype="f8").reshape(2, 3),
    }


def _wshed_shift_signed_values():
    return {
        "longitude": np.array([-170.0, -10.0, 10.0], dtype="f8"),
        "latitude": np.array([30.0, 40.0], dtype="f8"),
        "rain": np.arange(6, dtype="f8").reshape(2, 3),
    }


def _wshed_shift_build(values, folder):
    return {
        "ds": xr.Dataset(
            {"rain": (("latitude", "longitude"), np.asarray(values["rain"]))},
            coords={
                "latitude": np.asarray(values["latitude"]),
                "longitude": np.asarray(values["longitude"]),
            },
        )
    }


@lift(
    WSHED_SHIFT_KEY,
    cases={
        "unsigned": Case(values=_wshed_shift_unsigned_values, build=_wshed_shift_build),
        "signed": Case(values=_wshed_shift_signed_values, build=_wshed_shift_build),
    },
)
def wshed_shift_prepare(loaded):
    return {}, {"builtins.__equivalence_case_inputs__": loaded}


def wshed_shift_pick_unsigned(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {
            "ds": xr.Dataset(
                {"rain": (("latitude", "longitude"), np.arange(6, dtype="f8").reshape(2, 3))},
                coords={"latitude": np.array([30.0, 40.0]), "longitude": np.array([190.0, 250.0, 359.0])},
            )
        }
    result = namespace["transform_to_4326"](built["ds"])
    return {
        "longitude": result["longitude"].to_numpy().astype("f8"),
        "rain": result["rain"].to_numpy().astype("f8"),
    }


def wshed_shift_pick_signed(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {
            "ds": xr.Dataset(
                {"rain": (("latitude", "longitude"), np.arange(6, dtype="f8").reshape(2, 3))},
                coords={"latitude": np.array([30.0, 40.0]), "longitude": np.array([-170.0, -10.0, 10.0])},
            )
        }
    result = namespace["transform_to_4326"](built["ds"])
    return {
        "longitude": result["longitude"].to_numpy().astype("f8"),
        "rain": result["rain"].to_numpy().astype("f8"),
    }


test_wshed_shift_unsigned_longitude = equivalence(
    _evidence(WSHED, 139, 143, "shift longitude from 0-360 to signed", "reduction"),
    declaration=wshed_shift_prepare,
    new=red.new_side(WSHED_SHIFT_KEY),
    case="unsigned",
    hand_worked={
        "longitude": lambda value: list(value) == [-170.0, -110.0, -1.0],
        "rain": lambda value: list(value.ravel()) == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0],
    },
)(wshed_shift_pick_unsigned)

test_wshed_shift_signed_longitude_is_unchanged = equivalence(
    _evidence(WSHED, 139, 143, "shift longitude from 0-360 to signed", "reduction"),
    declaration=wshed_shift_prepare,
    new=red.new_side(WSHED_SHIFT_KEY),
    case="signed",
    hand_worked={
        "longitude": lambda value: list(value) == [-170.0, -10.0, 10.0],
        "rain": lambda value: list(value.ravel()) == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0],
    },
)(wshed_shift_pick_signed)

# ---------------------------------------------------------------------------
# _b_gen_wshed-precip-tseries-from-mrms.py:144-149 -- apply to MRMS, QAQC and AORC
# ---------------------------------------------------------------------------

WSHED_APPLY_KEY = f"{WSHED}:144-149"


def _wshed_apply_values():
    return {
        "longitude": np.array([190.0, 250.0, 359.0], dtype="f8"),
        "latitude": np.array([30.0, 40.0], dtype="f8"),
        "rain": np.arange(6, dtype="f8").reshape(2, 3),
    }


def _wshed_apply_signed_values():
    return {
        "longitude": np.array([-170.0, -10.0, 10.0], dtype="f8"),
        "latitude": np.array([30.0, 40.0], dtype="f8"),
        "rain": np.arange(6, dtype="f8").reshape(2, 3),
    }


def _wshed_apply_build(values, folder):
    def make():
        return xr.Dataset(
            {"rain": (("latitude", "longitude"), np.asarray(values["rain"]))},
            coords={
                "latitude": np.asarray(values["latitude"]),
                "longitude": np.asarray(values["longitude"]),
            },
        )

    return {"ds_mrms": make(), "ds_qaqc": make(), "ds_aorc": make()}


@lift(
    WSHED_APPLY_KEY,
    supporting=(f"{WSHED}:139-143",),
    cases={
        "unsigned": Case(values=_wshed_apply_values, build=_wshed_apply_build),
        "signed": Case(values=_wshed_apply_signed_values, build=_wshed_apply_build),
    },
)
def wshed_apply_prepare(loaded):
    return {
        "ds_mrms": loaded["ds_mrms"],
        "ds_qaqc": loaded["ds_qaqc"],
        "ds_aorc": loaded["ds_aorc"],
    }, {}


def wshed_apply_pick_unsigned(namespace):
    return {
        "mrms_longitude": namespace["ds_mrms"]["longitude"].to_numpy().astype("f8"),
        "qaqc_longitude": namespace["ds_qaqc"]["longitude"].to_numpy().astype("f8"),
        "aorc_longitude": namespace["ds_aorc"]["longitude"].to_numpy().astype("f8"),
    }


def wshed_apply_pick_signed(namespace):
    return {
        "mrms_longitude": namespace["ds_mrms"]["longitude"].to_numpy().astype("f8"),
        "qaqc_longitude": namespace["ds_qaqc"]["longitude"].to_numpy().astype("f8"),
        "aorc_longitude": namespace["ds_aorc"]["longitude"].to_numpy().astype("f8"),
    }


test_wshed_apply_unsigned = equivalence(
    _evidence(WSHED, 144, 149, "apply longitude convention to MRMS, QAQC and AORC", "reduction"),
    declaration=wshed_apply_prepare,
    new=red.new_side(WSHED_APPLY_KEY),
    case="unsigned",
    hand_worked={
        "mrms_longitude": lambda value: list(value) == [-170.0, -110.0, -1.0],
        "qaqc_longitude": lambda value: list(value) == [-170.0, -110.0, -1.0],
        "aorc_longitude": lambda value: list(value) == [-170.0, -110.0, -1.0],
    },
)(wshed_apply_pick_unsigned)

test_wshed_apply_signed = equivalence(
    _evidence(WSHED, 144, 149, "apply longitude convention to MRMS, QAQC and AORC", "reduction"),
    declaration=wshed_apply_prepare,
    new=red.new_side(WSHED_APPLY_KEY),
    case="signed",
    hand_worked={
        "mrms_longitude": lambda value: list(value) == [-170.0, -10.0, 10.0],
        "qaqc_longitude": lambda value: list(value) == [-170.0, -10.0, 10.0],
        "aorc_longitude": lambda value: list(value) == [-170.0, -10.0, 10.0],
    },
)(wshed_apply_pick_signed)

# ---------------------------------------------------------------------------
# _a_dwnld_and_process_water-level-data.py:207-273 -- water level, surge, csv, map, SWMM (defect b)
# ---------------------------------------------------------------------------

DWLD_KEY = f"{DWLD}:207-273"


def _dwld_default_values():
    return {
        "wl_time": np.array(["2020-01-01T00:00", "2020-01-01T00:06"], dtype="datetime64[s]"),
        "wl_value": np.array([3.0, 3.5], dtype="f8"),
        "tide_time": np.array(["2020-01-01T00:00", "2020-01-01T00:06"], dtype="datetime64[s]"),
        "tide_value": np.array([1.0, 1.5], dtype="f8"),
        "hourly_time": np.array(["2020-01-01T00:00"], dtype="datetime64[s]"),
        "hourly_value": np.array([2.0], dtype="f8"),
        "metadata_name": "Sewells Point",
        "metadata_lat": 36.9467,
        "metadata_lng": -76.3308,
    }


def _dwld_duplicates_values():
    return {
        "wl_time": np.array(
            ["2020-01-01T00:00", "2020-01-01T00:00", "2020-01-01T00:06", "2020-01-01T00:12"],
            dtype="datetime64[s]",
        ),
        "wl_value": np.array([3.0, 9.0, np.nan, 5.0], dtype="f8"),
        "tide_time": np.array(
            ["2020-01-01T00:00", "2020-01-01T00:00", "2020-01-01T00:06", "2020-01-01T00:12"],
            dtype="datetime64[s]",
        ),
        "tide_value": np.array([1.0, 7.0, 2.0, 1.0], dtype="f8"),
        "hourly_time": np.array(["2020-01-01T00:12", "2020-01-01T01:00"], dtype="datetime64[s]"),
        "hourly_value": np.array([4.0, 6.0], dtype="f8"),
        "metadata_name": "Sewells Point",
        "metadata_lat": 36.9467,
        "metadata_lng": -76.3308,
    }


def _dwld_build(values, folder):
    def frame(times, numbers, column):
        return pd.DataFrame({column: np.asarray(numbers, dtype="f8")}, index=pd.DatetimeIndex(times))

    station = types.SimpleNamespace(
        metadata={
            "name": str(values["metadata_name"]),
            "lat": float(values["metadata_lat"]),
            "lng": float(values["metadata_lng"]),
        }
    )
    return {
        "lst_dfs_wl": [frame(values["wl_time"], values["wl_value"], "v")],
        "lst_dfs_tide_pred": [frame(values["tide_time"], values["tide_value"], "v")],
        "lst_dfs_hourly_height": [frame(values["hourly_time"], values["hourly_value"], "v")],
        "sta": station,
        "f_out_a_meta": str(folder / "metadata.json"),
        "f_water_level_storm_surge": str(folder / "water_level.csv"),
        "f_water_level_storm_surge_hrly": str(folder / "water_level_hrly.csv"),
        "f_out_a_shp": str(folder / "gage.shp"),
        "f_out_swmm_waterlevel": str(folder / "water_level.dat"),
    }


@lift(
    DWLD_KEY,
    cases={
        "default": Case(values=_dwld_default_values, build=_dwld_build),
        "duplicates": Case(values=_dwld_duplicates_values, build=_dwld_build),
    },
)
def dwld_prepare(loaded):
    return {
        "pd": pd,
        "json": json,
        "gp": gp,
        "lst_dfs_wl": loaded["lst_dfs_wl"],
        "lst_dfs_tide_pred": loaded["lst_dfs_tide_pred"],
        "lst_dfs_hourly_height": loaded["lst_dfs_hourly_height"],
        "sta": loaded["sta"],
        "f_out_a_meta": loaded["f_out_a_meta"],
        "f_water_level_storm_surge": loaded["f_water_level_storm_surge"],
        "f_water_level_storm_surge_hrly": loaded["f_water_level_storm_surge_hrly"],
        "f_out_a_shp": loaded["f_out_a_shp"],
        "f_out_swmm_waterlevel": loaded["f_out_swmm_waterlevel"],
    }, {}


def dwld_pick_default(namespace):
    surge = pd.read_csv(namespace["f_water_level_storm_surge"], parse_dates=["date_time"])
    hourly = pd.read_csv(namespace["f_water_level_storm_surge_hrly"], parse_dates=["date_time"])
    meta = json.loads(Path(namespace["f_out_a_meta"]).read_text(encoding="utf-8"))
    shp = Path(namespace["f_out_a_shp"]).read_bytes()
    point = struct.unpack_from("<2d", shp, 112)
    lines = Path(namespace["f_out_swmm_waterlevel"]).read_text(encoding="utf-8").splitlines()
    return {
        "surge_time": surge["date_time"].to_numpy().astype("datetime64[s]"),
        "surge_waterlevel": surge["waterlevel_ft"].to_numpy().astype("f8"),
        "surge_tide": surge["tide_ft"].to_numpy().astype("f8"),
        "surge_ft": surge["surge_ft"].to_numpy().astype("f8"),
        "hourly_time": hourly["date_time"].to_numpy().astype("datetime64[s]"),
        "hourly_waterlevel": hourly["waterlevel_ft_hrly"].to_numpy().astype("f8"),
        "hourly_tide": hourly["tide_ft"].to_numpy().astype("f8"),
        "hourly_surge_ft": hourly["surge_ft_hrly"].to_numpy().astype("f8"),
        "gage_point_coordinates": np.array([point[0], point[1]], dtype="f8"),
        "metadata_name": np.array([meta["name"]], dtype=str),
        "metadata_lat": np.array(meta["lat"], dtype="f8"),
        "metadata_lng": np.array(meta["lng"], dtype="f8"),
        "swmm_lines": np.array(lines, dtype=str),
    }


def dwld_pick_duplicates(namespace):
    surge = pd.read_csv(namespace["f_water_level_storm_surge"], parse_dates=["date_time"])
    hourly = pd.read_csv(namespace["f_water_level_storm_surge_hrly"], parse_dates=["date_time"])
    meta = json.loads(Path(namespace["f_out_a_meta"]).read_text(encoding="utf-8"))
    shp = Path(namespace["f_out_a_shp"]).read_bytes()
    point = struct.unpack_from("<2d", shp, 112)
    lines = Path(namespace["f_out_swmm_waterlevel"]).read_text(encoding="utf-8").splitlines()
    return {
        "surge_time": surge["date_time"].to_numpy().astype("datetime64[s]"),
        "surge_waterlevel": surge["waterlevel_ft"].to_numpy().astype("f8"),
        "surge_tide": surge["tide_ft"].to_numpy().astype("f8"),
        "surge_ft": surge["surge_ft"].to_numpy().astype("f8"),
        "hourly_time": hourly["date_time"].to_numpy().astype("datetime64[s]"),
        "hourly_waterlevel": hourly["waterlevel_ft_hrly"].to_numpy().astype("f8"),
        "hourly_tide": hourly["tide_ft"].to_numpy().astype("f8"),
        "hourly_surge_ft": hourly["surge_ft_hrly"].to_numpy().astype("f8"),
        "gage_point_coordinates": np.array([point[0], point[1]], dtype="f8"),
        "metadata_name": np.array([meta["name"]], dtype=str),
        "metadata_lat": np.array(meta["lat"], dtype="f8"),
        "metadata_lng": np.array(meta["lng"], dtype="f8"),
        "swmm_lines": np.array(lines, dtype=str),
    }


_hand_dwld_default = {
    "surge_time": lambda value: (
        list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00", "2020-01-01T05:06:00"]
    ),
    "surge_waterlevel": lambda value: list(value) == [3.0, 3.5],
    "surge_tide": lambda value: list(value) == [1.0, 1.5],
    "surge_ft": lambda value: list(value) == [2.0, 2.0],
    "hourly_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00"],
    "hourly_waterlevel": lambda value: list(value) == [2.0],
    "hourly_tide": lambda value: list(value) == [1.0],
    "hourly_surge_ft": lambda value: list(value) == [1.0],
    "metadata_name": lambda value: list(value) == ["Sewells Point"],
    "metadata_lat": lambda value: float(value) == 36.9467,
    "metadata_lng": lambda value: float(value) == -76.3308,
    "swmm_lines": lambda value: (
        list(value)
        == [
            ";;Sewells Point Water Level Data",
            ";;Water Level (ft)",
            "01/01/2020\t05:00:00\t3.0",
            "01/01/2020\t05:06:00\t3.5",
        ]
    ),
}

_hand_dwld_duplicates = {
    "surge_time": lambda value: (
        list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00", "2020-01-01T05:12:00"]
    ),
    "surge_waterlevel": lambda value: list(value) == [3.0, 5.0],
    "surge_tide": lambda value: list(value) == [1.0, 1.0],
    "surge_ft": lambda value: list(value) == [2.0, 4.0],
    "hourly_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:12:00"],
    "hourly_waterlevel": lambda value: list(value) == [4.0],
    "hourly_tide": lambda value: list(value) == [1.0],
    "hourly_surge_ft": lambda value: list(value) == [3.0],
    "metadata_name": lambda value: list(value) == ["Sewells Point"],
    "metadata_lat": lambda value: float(value) == 36.9467,
    "metadata_lng": lambda value: float(value) == -76.3308,
    "swmm_lines": lambda value: (
        list(value)
        == [
            ";;Sewells Point Water Level Data",
            ";;Water Level (ft)",
            "01/01/2020\t05:00:00\t3.0",
            "01/01/2020\t05:12:00\t5.0",
        ]
    ),
}

test_dwld_water_level_default = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_prepare,
    new=red.new_side(DWLD_KEY),
    case="default",
    hand_worked=_hand_dwld_default,
    right={"gage_point_coordinates": np.array([-76.3308, 36.9467], dtype="f8")},
)(dwld_pick_default)

test_dwld_water_level_duplicates = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_prepare,
    new=red.new_side(DWLD_KEY),
    case="duplicates",
    hand_worked=_hand_dwld_duplicates,
    right={"gage_point_coordinates": np.array([-76.3308, 36.9467], dtype="f8")},
)(dwld_pick_duplicates)

# ---------------------------------------------------------------------------
# hpc/__utils.py:135-152 -- remove_vars
# ---------------------------------------------------------------------------

UTILS_REMOVE_KEY = f"{UTILS}:135-152"


def _utils_remove_present_values():
    return {"full": True}


def _utils_remove_absent_values():
    return {"full": False}


def _utils_remove_build(values, folder):
    coords = {"latitude": np.array([30.0, 40.0]), "longitude": np.array([-80.0, -70.0])}
    attrs = {"keep": "kept"}
    if bool(values["full"]):
        coords.update({"step": 0.0, "heightAboveSea": 0.0, "valid_time": np.datetime64("2020-01-01")})
        attrs.update({"source": "s", "problems": "p"})
    ds = xr.Dataset(
        {"rain": (("latitude", "longitude"), np.arange(4, dtype="f8").reshape(2, 2))},
        coords=coords,
        attrs=attrs,
    )
    return {"ds": ds}


@lift(
    UTILS_REMOVE_KEY,
    supporting=(f"{UTILS}:35-69",),
    cases={
        "present": Case(values=_utils_remove_present_values, build=_utils_remove_build),
        "absent": Case(values=_utils_remove_absent_values, build=_utils_remove_build),
    },
)
def utils_remove_prepare(loaded):
    return {}, {"builtins.__equivalence_case_inputs__": loaded}


def utils_remove_pick_present(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {
            "ds": xr.Dataset(
                {"rain": (("latitude", "longitude"), np.arange(4, dtype="f8").reshape(2, 2))},
                coords={
                    "latitude": np.array([30.0, 40.0]),
                    "longitude": np.array([-80.0, -70.0]),
                    "step": 0.0,
                    "heightAboveSea": 0.0,
                    "valid_time": np.datetime64("2020-01-01"),
                },
                attrs={"keep": "kept", "source": "s", "problems": "p"},
            )
        }
    result = namespace["remove_vars"](built["ds"])
    return {"ds": result.load()}


def utils_remove_pick_absent(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {
            "ds": xr.Dataset(
                {"rain": (("latitude", "longitude"), np.arange(4, dtype="f8").reshape(2, 2))},
                coords={"latitude": np.array([30.0, 40.0]), "longitude": np.array([-80.0, -70.0])},
                attrs={"keep": "kept"},
            )
        }
    result = namespace["remove_vars"](built["ds"])
    return {"ds": result.load()}


_hand_utils_remove = {
    "ds": lambda value: (
        dict(value.attrs) == {"keep": "kept"}
        and {str(name) for name in value.coords} == {"latitude", "longitude"}
        and list(value["rain"].values.ravel()) == [0.0, 1.0, 2.0, 3.0]
    )
}

test_utils_remove_vars_present = equivalence(
    _evidence(UTILS, 135, 152, "strip unneeded coordinates and attributes"),
    declaration=utils_remove_prepare,
    new=red.new_side(UTILS_REMOVE_KEY),
    case="present",
    hand_worked=_hand_utils_remove,
)(utils_remove_pick_present)

test_utils_remove_vars_absent = equivalence(
    _evidence(UTILS, 135, 152, "strip unneeded coordinates and attributes"),
    declaration=utils_remove_prepare,
    new=red.new_side(UTILS_REMOVE_KEY),
    case="absent",
    hand_worked=_hand_utils_remove,
)(utils_remove_pick_absent)

# ---------------------------------------------------------------------------
# hpc/__utils.py:153-156 -- degrees west to degrees east
# ---------------------------------------------------------------------------

UTILS_CONVERT_KEY = f"{UTILS}:153-156"


def _utils_convert_values():
    return {"x": 129.995}


def _utils_convert_build(values, folder):
    return {"x": float(values["x"])}


@lift(UTILS_CONVERT_KEY, cases={"west": Case(values=_utils_convert_values, build=_utils_convert_build)})
def utils_convert_prepare(loaded):
    return {}, {"builtins.__equivalence_case_inputs__": loaded}


def utils_convert_pick(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {"x": 129.995}
    value = namespace["__convert_degrees_west_to_degrees_east"](built["x"])
    return {"degrees_east": float(value)}


test_utils_convert_degrees_west = equivalence(
    _evidence(UTILS, 153, 156, "convert degrees west to degrees east"),
    declaration=utils_convert_prepare,
    new=red.new_side(UTILS_CONVERT_KEY),
    case="west",
    hand_worked={"degrees_east": lambda value: abs(float(value) - (360.0 - 129.995)) < 1e-9},
)(utils_convert_pick)

# ---------------------------------------------------------------------------
# hpc/__utils.py:157-196 -- return_corner_coords
# ---------------------------------------------------------------------------

UTILS_CORNERS_KEY = f"{UTILS}:157-196"


def _utils_corners_values():
    return {}


def _utils_corners_build(values, folder):
    return {}


@lift(
    UTILS_CORNERS_KEY,
    supporting=(f"{UTILS}:35-69", f"{UTILS}:153-156"),
    cases={"default": Case(values=_utils_corners_values, build=_utils_corners_build)},
)
def utils_corners_prepare(loaded):
    return {}, {}


def utils_corners_pick(namespace):
    nw_lat, nw_lon, se_lat, se_lon = namespace["return_corner_coords"]()
    return {
        "northwest_latitude": float(nw_lat),
        "northwest_longitude": float(nw_lon),
        "southeast_latitude": float(se_lat),
        "southeast_longitude": float(se_lon),
    }


test_utils_return_corner_coords = equivalence(
    _evidence(UTILS, 157, 196, "return the reference grid corner coordinates"),
    declaration=utils_corners_prepare,
    new=red.new_side(UTILS_CORNERS_KEY),
    case="default",
    hand_worked={
        "northwest_latitude": lambda value: abs(float(value) - 54.995) < 1e-9,
        "northwest_longitude": lambda value: abs(float(value) - (360.0 - 129.995)) < 1e-9,
        "southeast_latitude": lambda value: abs(float(value) - 20.005) < 1e-9,
        "southeast_longitude": lambda value: abs(float(value) - (360.0 - 60.005)) < 1e-9,
    },
)(utils_corners_pick)

# ---------------------------------------------------------------------------
# _da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:134-168 -- file selection and reference grid
# ---------------------------------------------------------------------------

CMBN_FILES_KEY = f"{CMBN}:134-168"


def _cmbn_files_standard_values():
    return {
        "mesonet_names": np.array(["mesonet_20200101-000000.grib2", "mesonet_20200101-000200.grib2"], dtype=str),
        "nssl_names": np.array(["nssl_20200101-000000.grib2"], dtype=str),
        "quantized_names": np.array([], dtype=str),
        "idx_names": np.array(["mesonet_20200101-000000.grib2.idx"], dtype=str),
        "use_quantized": False,
        "subset": False,
        "subset_size": 0,
        "reference_latitude": np.array([35.0, 36.0], dtype="f4"),
        "reference_longitude": np.array([-80.0, -79.0], dtype="f4"),
    }


def _cmbn_files_quantized_subset_values():
    return {
        "mesonet_names": np.array(["mesonet_20200101-000000.grib2"], dtype=str),
        "nssl_names": np.array(["nssl_20200101-000000.grib2"], dtype=str),
        "quantized_names": np.array(["quant_20200101-000000.nc"], dtype=str),
        "idx_names": np.array([], dtype=str),
        "use_quantized": True,
        "subset": True,
        "subset_size": 2,
        "reference_latitude": np.array([35.0, 36.0], dtype="f4"),
        "reference_longitude": np.array([-80.0, -79.0], dtype="f4"),
    }


def _cmbn_files_build(values, folder):
    for name in (*values["mesonet_names"], *values["nssl_names"], *values["quantized_names"], *values["idx_names"]):
        (folder / str(name)).write_bytes(b"")
    reference = xr.Dataset(
        {"rain": (("latitude", "longitude"), np.ones((2, 2), dtype="f8"))},
        coords={
            "latitude": np.asarray(values["reference_latitude"]),
            "longitude": np.asarray(values["reference_longitude"]),
        },
    )
    return {
        "names": {
            "fldr_mesonet_grib": str(folder / "mesonet_*.grib2"),
            "fldr_nssl_grib": str(folder / "nssl_*.grib2"),
            "fldr_mesonet_nc_frm_png": str(folder / "quant_*.nc"),
            "fldr_mesonet_grib_all": str(folder / "mesonet_*.grib2"),
            "use_quantized_data": bool(values["use_quantized"]),
            "use_subset_of_files_for_testing": bool(values["subset"]),
            "subset_size": int(values["subset_size"]),
            "in_date": "20200101",
        },
        "reference_dataset": reference,
    }


@lift(
    CMBN_FILES_KEY,
    cases={
        "standard": Case(values=_cmbn_files_standard_values, build=_cmbn_files_build),
        "quantized_subset": Case(values=_cmbn_files_quantized_subset_values, build=_cmbn_files_build),
    },
    adapted=True,
)
def cmbn_files_prepare(loaded):
    def open_dataset(path, **kwargs):
        return loaded["reference_dataset"]

    names = {"glob": glob, "xr": xr, "np": np, "os": os, "sys": sys, **loaded["names"]}
    return names, {"xarray.open_dataset": open_dataset}


def cmbn_files_pick_standard(namespace):
    folder = Path(namespace["f_most_recent_grib"]).parent
    entries = sorted(path.name for path in folder.iterdir())
    return {
        "files": np.array([Path(path).name for path in namespace["files"]], dtype=str),
        "directory_entries": np.array(entries, dtype=str),
        "deleted_index_files": np.array(bool(namespace["deleted_files"]), dtype=bool),
        "reference_latitude": namespace["v_lats_most_recent"].to_numpy().astype("f4"),
        "reference_longitude": namespace["v_lons_most_recent"].to_numpy().astype("f4"),
    }


def cmbn_files_pick_quantized_subset(namespace):
    folder = Path(namespace["f_most_recent_grib"]).parent
    entries = sorted(path.name for path in folder.iterdir())
    return {
        "files": np.array([Path(path).name for path in namespace["files"]], dtype=str),
        "directory_entries": np.array(entries, dtype=str),
        "deleted_index_files": np.array(bool(namespace["deleted_files"]), dtype=bool),
        "reference_latitude": namespace["v_lats_most_recent"].to_numpy().astype("f4"),
        "reference_longitude": namespace["v_lons_most_recent"].to_numpy().astype("f4"),
    }


test_cmbn_select_files_standard = equivalence(
    _evidence(CMBN, 134, 168, "select input files and newest-file reference grid"),
    declaration=cmbn_files_prepare,
    new=red.new_side(CMBN_FILES_KEY),
    case="standard",
    hand_worked={
        "files": lambda value: (
            list(value)
            == ["mesonet_20200101-000000.grib2", "mesonet_20200101-000200.grib2", "nssl_20200101-000000.grib2"]
        ),
        "directory_entries": lambda value: (
            list(value)
            == ["mesonet_20200101-000000.grib2", "mesonet_20200101-000200.grib2", "nssl_20200101-000000.grib2"]
        ),
        "deleted_index_files": lambda value: bool(value) is True,
        "reference_latitude": lambda value: list(value) == [35.0, 36.0],
        "reference_longitude": lambda value: list(value) == [-80.0, -79.0],
    },
)(cmbn_files_pick_standard)

test_cmbn_select_files_quantized_subset = equivalence(
    _evidence(CMBN, 134, 168, "select input files and newest-file reference grid"),
    declaration=cmbn_files_prepare,
    new=red.new_side(CMBN_FILES_KEY),
    case="quantized_subset",
    hand_worked={
        "files": lambda value: list(value) == ["mesonet_20200101-000000.grib2", "nssl_20200101-000000.grib2"],
        "directory_entries": lambda value: (
            list(value)
            == [
                "mesonet_20200101-000000.grib2",
                "nssl_20200101-000000.grib2",
                "quant_20200101-000000.nc",
            ]
        ),
        "deleted_index_files": lambda value: bool(value) is False,
        "reference_latitude": lambda value: list(value) == [35.0, 36.0],
        "reference_longitude": lambda value: list(value) == [-80.0, -79.0],
    },
)(cmbn_files_pick_quantized_subset)

# ---------------------------------------------------------------------------
# _da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:169-181 -- timestamp from file name
# ---------------------------------------------------------------------------

CMBN_TIMESTEP_KEY = f"{CMBN}:169-181"


def _cmbn_timestep_nc_values():
    return {"fname": "MRMS_201501200000.nc"}


def _cmbn_timestep_grib_values():
    return {"fname": "MRMS_20200101-120000.grib2"}


def _cmbn_timestep_build(values, folder):
    return {"fname": str(values["fname"])}


@lift(
    CMBN_TIMESTEP_KEY,
    cases={
        "nc": Case(values=_cmbn_timestep_nc_values, build=_cmbn_timestep_build),
        "grib2": Case(values=_cmbn_timestep_grib_values, build=_cmbn_timestep_build),
    },
)
def cmbn_timestep_prepare(loaded):
    return {"pd": pd}, {"builtins.__equivalence_case_inputs__": loaded}


def cmbn_timestep_pick_nc(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {"fname": "MRMS_201501200000.nc"}
    stamp = namespace["extract_file_timestep"](built["fname"])
    return {"timestep": np.datetime64(stamp.to_datetime64(), "s")}


def cmbn_timestep_pick_grib(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        built = {"fname": "MRMS_20200101-120000.grib2"}
    stamp = namespace["extract_file_timestep"](built["fname"])
    return {"timestep": np.datetime64(stamp.to_datetime64(), "s")}


test_cmbn_timestep_from_nc = equivalence(
    _evidence(CMBN, 169, 181, "parse timestamps from file names"),
    declaration=cmbn_timestep_prepare,
    new=red.new_side(CMBN_TIMESTEP_KEY),
    case="nc",
    hand_worked={"timestep": lambda value: str(np.datetime64(value, "s")) == "2015-01-20T00:00:00"},
)(cmbn_timestep_pick_nc)

test_cmbn_timestep_from_grib2 = equivalence(
    _evidence(CMBN, 169, 181, "parse timestamps from file names"),
    declaration=cmbn_timestep_prepare,
    new=red.new_side(CMBN_TIMESTEP_KEY),
    case="grib2",
    hand_worked={"timestep": lambda value: str(np.datetime64(value, "s")) == "2020-01-01T12:00:00"},
)(cmbn_timestep_pick_grib)

# ---------------------------------------------------------------------------
# _da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:182-410 -- loading and formatting data
# ---------------------------------------------------------------------------

CMBN_LOAD_KEY = f"{CMBN}:182-410"


def _cmbn_load_recent_values():
    return {
        "file_names": np.array(["mesonet_20200101-000000.grib2", "mesonet_20200101-000200.grib2"], dtype=str),
        "file_times": np.array(["2020-01-01T00:00:00", "2020-01-01T00:02:00"], dtype="datetime64[s]"),
        "grid_lat": np.array([35.0, 36.0], dtype="f8"),
        "grid_lon": np.array([-80.0, -79.0], dtype="f8"),
        "recent_lat": np.array([35.0, 36.0], dtype="f4"),
        "recent_lon": np.array([-80.0, -79.0], dtype="f4"),
    }


def _cmbn_load_reindexed_values():
    return {
        "file_names": np.array(["MRMS_20100101-000000.grib2", "MRMS_20100101-000200.grib2"], dtype=str),
        "file_times": np.array(["2010-01-01T00:00:00", "2010-01-01T00:02:00"], dtype="datetime64[s]"),
        "grid_lat": np.array([34.0, 35.0], dtype="f8"),
        "grid_lon": np.array([-82.0, -79.0], dtype="f8"),
        "recent_lat": np.array([35.0, 36.0], dtype="f4"),
        "recent_lon": np.array([-80.0, -79.0], dtype="f4"),
    }


def _cmbn_load_build(values, folder):
    datasets = {}
    files = []
    for index, (name, stamp) in enumerate(zip(values["file_names"], values["file_times"], strict=True)):
        path = folder / str(name)
        path.write_bytes(b"")
        files.append(str(path))
        time_value = np.datetime64(str(stamp), "s")
        datasets[str(name)] = xr.Dataset(
            {
                "unknown": (
                    ("time", "latitude", "longitude"),
                    (np.arange(4, dtype="f8").reshape(1, 2, 2) + float(index)),
                ),
                "surface": (("time", "latitude", "longitude"), np.zeros((1, 2, 2), dtype="f8")),
            },
            coords={
                "time": [time_value],
                "latitude": np.asarray(values["grid_lat"]),
                "longitude": np.asarray(values["grid_lon"]),
                "heightAboveSea": ("time", np.array([0.0])),
                "valid_time": ("time", [time_value]),
                "step": ("time", np.array([0], dtype="timedelta64[m]")),
            },
        )
    return {
        "files": files,
        "datasets": datasets,
        "in_date": "20200101",
        "recent_lat": xr.DataArray(np.asarray(values["recent_lat"]), dims="latitude"),
        "recent_lon": xr.DataArray(np.asarray(values["recent_lon"]), dims="longitude"),
    }


@lift(
    CMBN_LOAD_KEY,
    supporting=(f"{CMBN}:169-181",),
    cases={
        "recent": Case(values=_cmbn_load_recent_values, build=_cmbn_load_build),
        "reindexed": Case(values=_cmbn_load_reindexed_values, build=_cmbn_load_build),
    },
    adapted=True,
)
def cmbn_load_prepare(loaded):
    datasets = loaded["datasets"]

    def open_dataset(path, **kwargs):
        return datasets[Path(path).name]

    def open_file(path, **kwargs):
        return types.SimpleNamespace()

    names = {
        "Path": Path,
        "files": loaded["files"],
        "in_date": loaded["in_date"],
        "urllib": urllib,
        "gzip": gzip,
        "shutil": shutil,
        "cfgrib": cfgrib,
        "gc": gc,
        "sys": sys,
        "time": time,
        "os": os,
        "xr": xr,
        "np": np,
        "pd": pd,
        "v_lats_most_recent": loaded["recent_lat"],
        "v_lons_most_recent": loaded["recent_lon"],
    }
    return names, {"xarray.open_dataset": open_dataset, "cfgrib.open_file": open_file}


def cmbn_load_pick_recent(namespace):
    ds = namespace["ds_comb"].compute()
    rendered = ";".join(
        f"{key}=" + (json.dumps(value, sort_keys=True, default=str) if isinstance(value, dict) else repr(value))
        for key, value in sorted(ds.attrs.items())
    )
    return {
        "rainrate": np.asarray(ds["rainrate"].values, dtype="f8"),
        "latitude": np.asarray(ds["latitude"].values, dtype="f4"),
        "longitude": np.asarray(ds["longitude"].values, dtype="f4"),
        "time": np.asarray(ds["time"].values).astype("datetime64[s]"),
        "attrs": np.array([rendered], dtype=str),
    }


def cmbn_load_pick_reindexed(namespace):
    ds = namespace["ds_comb"].compute()
    rendered = ";".join(
        f"{key}=" + (json.dumps(value, sort_keys=True, default=str) if isinstance(value, dict) else repr(value))
        for key, value in sorted(ds.attrs.items())
    )
    return {
        "rainrate": np.asarray(ds["rainrate"].values, dtype="f8"),
        "latitude": np.asarray(ds["latitude"].values, dtype="f4"),
        "longitude": np.asarray(ds["longitude"].values, dtype="f4"),
        "time": np.asarray(ds["time"].values).astype("datetime64[s]"),
        "attrs": np.array([rendered], dtype=str),
    }


_hand_cmbn_load_recent = {
    "rainrate": lambda value: (
        value.shape == (2, 2, 2) and float(value[0, 0, 0]) == 0.0 and float(value[1, 0, 0]) == 1.0
    ),
    "latitude": lambda value: list(value) == [35.0, 36.0],
    "longitude": lambda value: list(value) == [-80.0, -79.0],
    "time": lambda value: (
        [str(item) for item in np.asarray(value).astype("datetime64[s]")]
        == ["2020-01-01T00:00:00", "2020-01-01T00:02:00"]
    ),
}

_hand_cmbn_load_reindexed = {
    "rainrate": lambda value: (
        value.shape == (2, 2, 2) and float(value[0, 0, 0]) == 0.0 and float(value[1, 0, 0]) == 1.0
    ),
    "latitude": lambda value: list(value) == [35.0, 36.0],
    "longitude": lambda value: list(value) == [-80.0, -79.0],
    "time": lambda value: (
        [str(item) for item in np.asarray(value).astype("datetime64[s]")]
        == ["2010-01-01T00:00:00", "2010-01-01T00:02:00"]
    ),
}

test_cmbn_load_and_format_recent = equivalence(
    _evidence(CMBN, 182, 410, "combine GRIB files, align grid and assign attributes", "reduction"),
    declaration=cmbn_load_prepare,
    new=red.new_side(CMBN_LOAD_KEY),
    case="recent",
    hand_worked=_hand_cmbn_load_recent,
)(cmbn_load_pick_recent)

test_cmbn_load_and_format_reindexed = equivalence(
    _evidence(CMBN, 182, 410, "combine GRIB files, align grid and assign attributes", "reduction"),
    declaration=cmbn_load_prepare,
    new=red.new_side(CMBN_LOAD_KEY),
    case="reindexed",
    hand_worked=_hand_cmbn_load_reindexed,
)(cmbn_load_pick_reindexed)

# ---------------------------------------------------------------------------
# _da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:429-651 -- process_for_rainyday
# ---------------------------------------------------------------------------

CMBN_PROCESS_KEY = f"{CMBN}:429-651"


def _cmbn_process_standard_values():
    times = np.arange(np.datetime64("2020-01-01T00:00"), np.datetime64("2020-01-02T00:00"), np.timedelta64(2, "m"))
    rain = np.arange(720 * 4, dtype="f8").reshape(720, 2, 2)
    rain[0, 0, 0] = -1.0
    rain[1, 0, 0] = 9500.0
    return {
        "time": times,
        "latitude": np.array([20.005, 20.015], dtype="f8"),
        "longitude": np.array([230.005, 230.015], dtype="f8"),
        "rainrate": rain,
        "recent_latitude": np.array([20.005, 20.015], dtype="f8"),
        "recent_longitude": np.array([230.005, 230.015], dtype="f8"),
        "corners": np.array([20.015, 230.005, 20.005, 230.015], dtype="f8"),
        "time_units": "proceeding",
        "rainrate_units": "mm_per_hour",
        "longitude_units": "degrees_east",
        "gridcell_feature": "center",
        "extra_true": True,
        "extra_false": False,
    }


def _cmbn_process_convert_values():
    return {
        "time": np.array(
            ["2020-01-01T00:00", "2020-01-01T00:05", "2020-01-01T00:10", "2020-01-01T00:15"],
            dtype="datetime64[m]",
        ),
        "latitude": np.array([20.0, 20.01], dtype="f8"),
        "longitude": np.array([-129.995, -129.985], dtype="f8"),
        "rainrate": np.array(
            [
                [[1.0, 2.0], [3.0, 4.0]],
                [[5.0, 6.0], [7.0, 8.0]],
                [[9.0, 10.0], [11.0, 12.0]],
                [[13.0, 14.0], [15.0, 16.0]],
            ],
            dtype="f8",
        ),
        "recent_latitude": np.array([21.0, 22.0], dtype="f8"),
        "recent_longitude": np.array([231.0, 232.0], dtype="f8"),
        "corners": np.array([54.995, 230.005, 20.005, 230.015], dtype="f8"),
        "time_units": "preceding",
        "rainrate_units": "mm",
        "longitude_units": "degrees_west",
        "gridcell_feature": "lower_left",
        "extra_true": True,
        "extra_false": False,
    }


def _cmbn_process_nonstandard_values():
    return {
        "time": np.array(
            [
                "2020-01-01T00:00",
                "2020-01-01T00:07",
                "2020-01-01T00:14",
                "2020-01-01T00:21",
                "2020-01-01T00:28",
                "2020-01-01T00:35",
            ],
            dtype="datetime64[m]",
        ),
        "latitude": np.array([20.0, 20.01], dtype="f8"),
        "longitude": np.array([230.005, 400.0], dtype="f8"),
        "rainrate": np.arange(6 * 4, dtype="f8").reshape(6, 2, 2),
        "recent_latitude": np.array([20.0, 20.01], dtype="f8"),
        "recent_longitude": np.array([230.005, 400.0], dtype="f8"),
        "corners": np.array([20.01, 230.005, 20.0, 400.0], dtype="f8"),
        "time_units": "proceeding",
        "rainrate_units": "mm_per_hour",
        "longitude_units": "degrees_east",
        "gridcell_feature": "center",
        "extra_true": True,
        "extra_false": False,
    }


def _cmbn_process_even_gap_values():
    return {
        "time": np.array(
            ["2020-01-01T00:00", "2020-01-01T00:04", "2020-01-01T00:12", "2020-01-01T00:16"],
            dtype="datetime64[m]",
        ),
        "latitude": np.array([20.0, 20.01], dtype="f8"),
        "longitude": np.array([230.005, 230.015], dtype="f8"),
        "rainrate": np.arange(4 * 4, dtype="f8").reshape(4, 2, 2),
        "recent_latitude": np.array([20.0, 20.01], dtype="f8"),
        "recent_longitude": np.array([230.005, 230.015], dtype="f8"),
        "corners": np.array([20.01, 230.005, 20.0, 230.015], dtype="f8"),
        "time_units": "proceeding",
        "rainrate_units": "mm_per_hour",
        "longitude_units": "degrees_east",
        "gridcell_feature": "center",
        "extra_true": True,
        "extra_false": False,
    }


def _cmbn_process_fifteen_minutes_values():
    return {
        "time": np.array(
            ["2020-01-01T00:00", "2020-01-01T00:15", "2020-01-01T00:30", "2020-01-01T00:45"],
            dtype="datetime64[m]",
        ),
        "latitude": np.array([20.0, 20.01], dtype="f8"),
        "longitude": np.array([230.005, 230.015], dtype="f8"),
        "rainrate": np.arange(4 * 4, dtype="f8").reshape(4, 2, 2),
        "recent_latitude": np.array([20.0, 20.01], dtype="f8"),
        "recent_longitude": np.array([230.005, 230.015], dtype="f8"),
        "corners": np.array([20.01, 230.005, 20.0, 230.015], dtype="f8"),
        "time_units": "proceeding",
        "rainrate_units": "mm_per_hour",
        "longitude_units": "degrees_east",
        "gridcell_feature": "center",
        "extra_true": True,
        "extra_false": False,
    }


def _cmbn_process_unrecognized_values():
    return {
        "time": np.array(["2020-01-01T00:00", "2020-01-01T00:02"], dtype="datetime64[m]"),
        "latitude": np.array([20.005, 20.015], dtype="f8"),
        "longitude": np.array([230.005, 230.015], dtype="f8"),
        "rainrate": np.arange(2 * 4, dtype="f8").reshape(2, 2, 2),
        "recent_latitude": np.array([20.005, 20.015], dtype="f8"),
        "recent_longitude": np.array([230.005, 230.015], dtype="f8"),
        "corners": np.array([20.015, 230.005, 20.005, 230.015], dtype="f8"),
        "time_units": "unstated",
        "rainrate_units": "unstated",
        "longitude_units": "unstated",
        "gridcell_feature": "unstated",
        "extra_true": True,
        "extra_false": False,
    }


def _cmbn_process_build(values, folder):
    ds = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), np.asarray(values["rainrate"]))},
        coords={
            "time": np.asarray(values["time"]),
            "latitude": np.asarray(values["latitude"]),
            "longitude": np.asarray(values["longitude"]),
        },
        attrs={
            "time_units": str(values["time_units"]),
            "rainrate_units": str(values["rainrate_units"]),
            "longitude_units": str(values["longitude_units"]),
            "gridcell_feature_represented_by_coordinate": str(values["gridcell_feature"]),
            "data_source": {"origin": "test"},
            "warnings": {
                "grid_is_unchanged_between_timesteps": "True",
                "standard_timestep": "True",
                "data_complete_ie_no_missing_timesteps": "True",
                "data_conforms_to_standard_grid_dimensions": "True",
            },
            "extra_true": bool(values["extra_true"]),
            "extra_false": bool(values["extra_false"]),
        },
    )
    corners = np.asarray(values["corners"], dtype="f8")
    return {
        "ds_comb": ds,
        "v_lats_most_recent": xr.DataArray(np.asarray(values["recent_latitude"]), dims="latitude"),
        "v_lons_most_recent": xr.DataArray(np.asarray(values["recent_longitude"]), dims="longitude"),
        "lst_problems": [],
        "corners": [float(item) for item in corners],
    }


@lift(
    CMBN_PROCESS_KEY,
    supporting=(f"{CMBN}:411-428",),
    cases={
        "standard": Case(values=_cmbn_process_standard_values, build=_cmbn_process_build),
        "convert": Case(values=_cmbn_process_convert_values, build=_cmbn_process_build),
        "nonstandard": Case(values=_cmbn_process_nonstandard_values, build=_cmbn_process_build),
        "even_gap": Case(values=_cmbn_process_even_gap_values, build=_cmbn_process_build),
        "fifteen_minutes": Case(values=_cmbn_process_fifteen_minutes_values, build=_cmbn_process_build),
        "unrecognized": Case(values=_cmbn_process_unrecognized_values, build=_cmbn_process_build),
    },
    adapted=True,
)
def cmbn_process_prepare(loaded):
    corners = loaded["corners"]
    names = {
        "stats": stats,
        "pd": pd,
        "np": np,
        "s_nw_corner_lat": corners[0],
        "s_nw_corner_lon": corners[1],
        "s_se_corner_lat": corners[2],
        "s_se_corner_lon": corners[3],
    }
    return names, {"builtins.__equivalence_case_inputs__": loaded}


def cmbn_process_pick_standard(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        raise RuntimeError("the declared case inputs are not installed")
    result = namespace["process_for_rainyday"](
        built["ds_comb"], built["v_lats_most_recent"], built["v_lons_most_recent"], built["lst_problems"]
    )
    time_values = np.asarray(result["time"].values).astype("datetime64[s]")
    result = result.drop_vars("time")
    return {
        "ds_comb": result.compute(),
        "time": time_values,
        "problems": np.array([str(built["lst_problems"])], dtype=str),
    }


def cmbn_process_pick_convert(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        raise RuntimeError("the declared case inputs are not installed")
    result = namespace["process_for_rainyday"](
        built["ds_comb"], built["v_lats_most_recent"], built["v_lons_most_recent"], built["lst_problems"]
    )
    time_values = np.asarray(result["time"].values).astype("datetime64[s]")
    result = result.drop_vars("time")
    return {
        "ds_comb": result.compute(),
        "time": time_values,
        "problems": np.array([str(built["lst_problems"])], dtype=str),
    }


def cmbn_process_pick_nonstandard(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        raise RuntimeError("the declared case inputs are not installed")
    result = namespace["process_for_rainyday"](
        built["ds_comb"], built["v_lats_most_recent"], built["v_lons_most_recent"], built["lst_problems"]
    )
    time_values = np.asarray(result["time"].values).astype("datetime64[s]")
    result = result.drop_vars("time")
    return {
        "ds_comb": result.compute(),
        "time": time_values,
        "problems": np.array([str(built["lst_problems"])], dtype=str),
    }


def cmbn_process_pick_even_gap(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        raise RuntimeError("the declared case inputs are not installed")
    result = namespace["process_for_rainyday"](
        built["ds_comb"], built["v_lats_most_recent"], built["v_lons_most_recent"], built["lst_problems"]
    )
    time_values = np.asarray(result["time"].values).astype("datetime64[s]")
    result = result.drop_vars("time")
    return {
        "ds_comb": result.compute(),
        "time": time_values,
        "problems": np.array([str(built["lst_problems"])], dtype=str),
    }


def cmbn_process_pick_fifteen_minutes(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        raise RuntimeError("the declared case inputs are not installed")
    result = namespace["process_for_rainyday"](
        built["ds_comb"], built["v_lats_most_recent"], built["v_lons_most_recent"], built["lst_problems"]
    )
    time_values = np.asarray(result["time"].values).astype("datetime64[s]")
    result = result.drop_vars("time")
    return {
        "ds_comb": result.compute(),
        "time": time_values,
        "problems": np.array([str(built["lst_problems"])], dtype=str),
    }


def cmbn_process_pick_unrecognized(namespace):
    built = getattr(__import__("builtins"), "__equivalence_case_inputs__", None)
    if built is None:
        raise RuntimeError("the declared case inputs are not installed")
    result = namespace["process_for_rainyday"](
        built["ds_comb"], built["v_lats_most_recent"], built["v_lons_most_recent"], built["lst_problems"]
    )
    time_values = np.asarray(result["time"].values).astype("datetime64[s]")
    result = result.drop_vars("time")
    return {
        "ds_comb": result.compute(),
        "time": time_values,
        "problems": np.array([str(built["lst_problems"])], dtype=str),
    }


test_cmbn_process_standard = equivalence(
    _evidence(CMBN, 429, 651, "standardize timestep, units, grid and bad values", "reduction"),
    declaration=cmbn_process_prepare,
    new=red.new_side(CMBN_PROCESS_KEY),
    case="standard",
    hand_worked={
        "ds_comb": lambda value: (
            value.attrs.get("time_step_min") == "0 days 00:02:00"
            and value.attrs.get("gridcell_feature_represented_by_coordinate") == "upper_left"
            and np.isnan(value["rainrate"].values[0, 0, 0])
            and np.isnan(value["rainrate"].values[1, 0, 0])
            and value.attrs.get("problems") == "none detected"
        ),
    },
)(cmbn_process_pick_standard)

test_cmbn_process_convert = equivalence(
    _evidence(CMBN, 429, 651, "standardize timestep, units, grid and bad values", "reduction"),
    declaration=cmbn_process_prepare,
    new=red.new_side(CMBN_PROCESS_KEY),
    case="convert",
    hand_worked={
        "ds_comb": lambda value: (
            value.attrs.get("rainrate_units") == "mm_per_hour"
            and value.attrs.get("longitude_units") == "degrees_east"
            and value.attrs.get("standard_timestep") == "True"
            and value.attrs.get("data_complete_ie_no_missing_timesteps") == "False"
            and value.attrs.get("coordinates_adjusted_to_conform_to_modern_grid") == "True"
        ),
    },
)(cmbn_process_pick_convert)

test_cmbn_process_nonstandard = equivalence(
    _evidence(CMBN, 429, 651, "standardize timestep, units, grid and bad values", "reduction"),
    declaration=cmbn_process_prepare,
    new=red.new_side(CMBN_PROCESS_KEY),
    case="nonstandard",
    hand_worked={"ds_comb": lambda value: value["rainrate"].dims == ("time", "latitude", "longitude")},
)(cmbn_process_pick_nonstandard)

test_cmbn_process_even_gap = equivalence(
    _evidence(CMBN, 429, 651, "standardize timestep, units, grid and bad values", "reduction"),
    declaration=cmbn_process_prepare,
    new=red.new_side(CMBN_PROCESS_KEY),
    case="even_gap",
    hand_worked={
        "ds_comb": lambda value: (
            value.attrs.get("time_step_min") == "0 days 00:02:00"
            and value.attrs.get("standard_timestep") == "True"
            and value.attrs.get("data_complete_ie_no_missing_timesteps") == "False"
        )
    },
)(cmbn_process_pick_even_gap)

test_cmbn_process_fifteen_minutes = equivalence(
    _evidence(CMBN, 429, 651, "standardize timestep, units, grid and bad values", "reduction"),
    declaration=cmbn_process_prepare,
    new=red.new_side(CMBN_PROCESS_KEY),
    case="fifteen_minutes",
    hand_worked={
        "ds_comb": lambda value: (
            value.attrs.get("time_step_min") == "0 days 00:05:00"
            and value.attrs.get("data_complete_ie_no_missing_timesteps") == "False"
        )
    },
)(cmbn_process_pick_fifteen_minutes)

test_cmbn_process_unrecognized = equivalence(
    _evidence(CMBN, 429, 651, "standardize timestep, units, grid and bad values", "reduction"),
    declaration=cmbn_process_prepare,
    new=red.new_side(CMBN_PROCESS_KEY),
    case="unrecognized",
    hand_worked={
        "ds_comb": lambda value: (
            value.attrs.get("problems") != "none detected"
            and value.attrs.get("gridcell_feature_represented_by_coordinate") == "upper_left"
        )
    },
)(cmbn_process_pick_unrecognized)


# ---------------------------------------------------------------------------
# Stored reference values: every declared case, old and today
# ---------------------------------------------------------------------------

EXPECTED = [
    rv.Expected(a2_assign_prepare, a2_assign_pick, "default", "old"),
    rv.Expected(a2_assign_prepare, a2_assign_pick, "default", "today"),
    rv.Expected(a2_apply_prepare, a2_apply_pick, "default", "old"),
    rv.Expected(a2_apply_prepare, a2_apply_pick, "default", "today"),
    rv.Expected(a2_events_prepare, a2_events_pick, "default", "old"),
    rv.Expected(a2_events_prepare, a2_events_pick, "default", "today"),
    rv.Expected(a1_prepare, a1_pick_present, "present", "old"),
    rv.Expected(a1_prepare, a1_pick_present, "present", "today"),
    rv.Expected(a1_prepare, a1_pick_absent, "absent", "old"),
    rv.Expected(a1_prepare, a1_pick_absent, "absent", "today"),
    rv.Expected(ncei_prepare, ncei_pick, "default", "old"),
    rv.Expected(ncei_prepare, ncei_pick, "default", "today"),
    rv.Expected(wshed_shift_prepare, wshed_shift_pick_unsigned, "unsigned", "old"),
    rv.Expected(wshed_shift_prepare, wshed_shift_pick_unsigned, "unsigned", "today"),
    rv.Expected(wshed_shift_prepare, wshed_shift_pick_signed, "signed", "old"),
    rv.Expected(wshed_shift_prepare, wshed_shift_pick_signed, "signed", "today"),
    rv.Expected(wshed_apply_prepare, wshed_apply_pick_unsigned, "unsigned", "old"),
    rv.Expected(wshed_apply_prepare, wshed_apply_pick_unsigned, "unsigned", "today"),
    rv.Expected(wshed_apply_prepare, wshed_apply_pick_signed, "signed", "old"),
    rv.Expected(wshed_apply_prepare, wshed_apply_pick_signed, "signed", "today"),
    rv.Expected(dwld_prepare, dwld_pick_default, "default", "old"),
    rv.Expected(dwld_prepare, dwld_pick_default, "default", "today"),
    rv.Expected(dwld_prepare, dwld_pick_duplicates, "duplicates", "old"),
    rv.Expected(dwld_prepare, dwld_pick_duplicates, "duplicates", "today"),
    rv.Expected(utils_remove_prepare, utils_remove_pick_present, "present", "old"),
    rv.Expected(utils_remove_prepare, utils_remove_pick_present, "present", "today"),
    rv.Expected(utils_remove_prepare, utils_remove_pick_absent, "absent", "old"),
    rv.Expected(utils_remove_prepare, utils_remove_pick_absent, "absent", "today"),
    rv.Expected(utils_convert_prepare, utils_convert_pick, "west", "old"),
    rv.Expected(utils_convert_prepare, utils_convert_pick, "west", "today"),
    rv.Expected(utils_corners_prepare, utils_corners_pick, "default", "old"),
    rv.Expected(utils_corners_prepare, utils_corners_pick, "default", "today"),
    rv.Expected(cmbn_files_prepare, cmbn_files_pick_standard, "standard", "old"),
    rv.Expected(cmbn_files_prepare, cmbn_files_pick_standard, "standard", "today"),
    rv.Expected(cmbn_files_prepare, cmbn_files_pick_quantized_subset, "quantized_subset", "old"),
    rv.Expected(cmbn_files_prepare, cmbn_files_pick_quantized_subset, "quantized_subset", "today"),
    rv.Expected(cmbn_timestep_prepare, cmbn_timestep_pick_nc, "nc", "old"),
    rv.Expected(cmbn_timestep_prepare, cmbn_timestep_pick_nc, "nc", "today"),
    rv.Expected(cmbn_timestep_prepare, cmbn_timestep_pick_grib, "grib2", "old"),
    rv.Expected(cmbn_timestep_prepare, cmbn_timestep_pick_grib, "grib2", "today"),
    rv.Expected(cmbn_load_prepare, cmbn_load_pick_recent, "recent", "old"),
    rv.Expected(cmbn_load_prepare, cmbn_load_pick_recent, "recent", "today"),
    rv.Expected(cmbn_load_prepare, cmbn_load_pick_reindexed, "reindexed", "old"),
    rv.Expected(cmbn_load_prepare, cmbn_load_pick_reindexed, "reindexed", "today"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_standard, "standard", "old"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_standard, "standard", "today"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_convert, "convert", "old"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_convert, "convert", "today"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_nonstandard, "nonstandard", "old"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_nonstandard, "nonstandard", "today"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_even_gap, "even_gap", "old"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_even_gap, "even_gap", "today"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_fifteen_minutes, "fifteen_minutes", "old"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_fifteen_minutes, "fifteen_minutes", "today"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_unrecognized, "unrecognized", "old"),
    rv.Expected(cmbn_process_prepare, cmbn_process_pick_unrecognized, "unrecognized", "today"),
]


def test_stored_values_are_valid():
    result = rv.check(ROOT, EXPECTED)
    assert isinstance(result, Clean), result
