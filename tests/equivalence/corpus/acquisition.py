"""Equivalence tests of the ten acquisition rows.

Every row of the register's acquisition system is cited here with named cases, stored values and a
hand-worked answer. A script row runs with ``run_script`` against the stand-in programs; a Python
row runs through ``run_lift`` with stand-ins for the outside service, the S3 store, the clock and the
local path module. No test imports or reaches a real server.
"""

from __future__ import annotations

import datetime
import gc
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
import types
import urllib.request
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rioxarray  # noqa: F401  (registers the .rio accessor used by the lifted text)
import xarray as xr

from hydro_fetch.equivalence import corpus_record, lift_runner, red_on_arrival, reference_values
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.licence import Exact
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from tests.equivalence.corpus import query as _q
from tests.equivalence.stand_ins import (  # noqa: F401
    Clock,
    StandIns,
    TideRequest,
    network_refused,
)

_ROOT = Path(__file__).resolve().parents[3]
_LEGACY = "_old_code_to_refactor"
_A2 = f"{_LEGACY}/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py"
_A_WL = f"{_LEGACY}/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py"
_AA = f"{_LEGACY}/hpc/aa_download_mrms_nssl.sh"
_AB = f"{_LEGACY}/hpc/ab_unzip_mrms_grib_nssl.sh"
_C = f"{_LEGACY}/hpc/c_download_mrms_mesonet.sh"
_D = f"{_LEGACY}/hpc/d_download_AORC.sh"
_UTILS = f"{_LEGACY}/hpc/__utils.sh:1-275"

_A2_CONSTANTS = f"{_A2}:1-29"
_A2_LOAD = f"{_A2}:50-68"
_A2_CALL = f"{_A2}:69-71"
_WL_PARAMS = f"{_A_WL}:10-74"
_WL_DATA = f"{_A_WL}:75-122"
_WL_LOOP = f"{_A_WL}:123-206"
_AA_KEY = f"{_AA}:1-36"
_AB_KEY = f"{_AB}:1-52"
_C_KEY = f"{_C}:1-102"
_D_KEY = f"{_D}:1-65"


def _evidence(path: str, first: int, last: int, capability: str, operation_class: str = "elementwise") -> Evidence:
    data = cut_range(_ROOT, path, first, last)
    return Evidence(
        path=path,
        start_line=first,
        end_line=last,
        segment_digest=label(RULE, data),
        extraction_method="lifted",
        operation_class=operation_class,
        rejected_arms=RejectedArms(capability),
        reference_value=None,
        known_limits=("oracle-from-lift",),
    )


def _script_test(picker, *, evidence, declaration, new, case, licences, hand_worked):
    """Wrap a shell row in ``equivalence`` while the old side runs through ``run_script``.

    The decorator's old side always calls ``run_lift``; a shell item needs ``run_script`` to run with
    bash in a temporary folder. The runner is swapped for the duration of the test and restored.
    """

    test = picker
    wrapped = equivalence(
        evidence=evidence,
        declaration=declaration,
        new=new,
        case=case,
        licences=licences,
        hand_worked=hand_worked,
    )(picker)

    def run():
        _ = (evidence, declaration, hand_worked, test, case)
        import hydro_fetch.equivalence.decorator as _decorator

        previous = _decorator.run_lift
        _decorator.run_lift = lift_runner.run_script
        try:
            wrapped()
        finally:
            _decorator.run_lift = previous

    run.__name__ = picker.__name__
    return run


def _expected_rainrate(
    latitude: list[float],
    longitude: list[float],
    data: np.ndarray,
    years: list[int],
    *,
    converted: bool = True,
):
    lat = np.array(latitude, dtype=np.float64)
    lon = np.array(longitude, dtype=np.float64)
    if converted:
        lon = lon + 360.0
    times = np.array(
        [f"{year}-01-01T{hour}:00:00" for year in years for hour in ("00", "01")],
        dtype="datetime64[ns]",
    )
    frames = [np.asarray(data, dtype=np.float64) for _ in years]
    merged = np.concatenate(frames, axis=0) if frames else np.array([], dtype=np.float64)
    return xr.DataArray(
        merged,
        dims=("time", "latitude", "longitude"),
        coords={
            "time": ("time", times),
            "latitude": ("latitude", lat),
            "longitude": ("longitude", lon),
        },
        name="rainrate",
    )


_SUPPORTED = ("water_level", "predictions", "hourly_height")
"""The products the package retrieves: the legacy four without the high and low waters (DQ-2)."""


def _co_ops_requests(calls: list[tuple[str, str]], products: tuple[str, ...] = (*_SUPPORTED, "high_low")) -> np.str_:
    lines = []
    for begin, end in calls:
        for product in products:
            lines.append(f"8638610|{product}|{begin}|{end}|NAVD|english|lst")
    return np.str_("\n".join(lines))


def _right(expected: dict):
    """The corrected value of each named output, compared whole."""

    def right(output, value):
        return output in expected and np.array_equal(value, expected[output])

    return right


def _tide_values(begin_text: str, product: str) -> np.ndarray:
    base = {"water_level": 1.0, "predictions": 0.5, "hourly_height": 2.0, "high_low": 3.0}[product]
    shift = {"water_level": 0.07, "predictions": 0.03, "hourly_height": 0.11, "high_low": 0.05}[product]
    offset = datetime.date.fromisoformat(begin_text).toordinal() % 13
    return np.array([round(base + shift * ((offset + step) % 11), 4) for step in (0, 1)], dtype=np.float64)


def _tide_values_for(begin_texts: list[str], product: str) -> np.ndarray:
    return np.concatenate([_tide_values(begin, product) for begin in begin_texts])


def _tide_index(begin_texts: list[str]) -> np.ndarray:
    stamps = []
    for text in begin_texts:
        stamps.append(np.datetime64(f"{text}T00:00:00", "ns"))
        stamps.append(np.datetime64(f"{text}T12:00:00", "ns"))
    return np.array(stamps, dtype="datetime64[ns]")


# ---------------------------------------------------------------------------
# AORC: the constants (lines 1-29)


def _a2_constants_values():
    return {}


def _a2_constants_build(values, folder):
    return {"folder": folder}


@lift(_A2_CONSTANTS, cases={"default": Case(values=_a2_constants_values, build=_a2_constants_build)})
def _a2_constants_prepare(loaded):
    return {}, {"_paths": types.ModuleType("_paths"), "_local_utils": types.ModuleType("_local_utils")}


_decl_a2_constants = _a2_constants_prepare


def _pick_a2_constants(namespace):
    return {
        "current_year": namespace["current_year"],
        "base_url": np.str_(namespace["base_url"]),
    }


test_a2_constants = equivalence(
    evidence=_evidence(_A2, 1, 29, "AORC bucket URL and end year"),
    declaration=_decl_a2_constants,
    new=red_on_arrival.new_side(_A2_CONSTANTS),
    case="default",
    licences={"current_year": Exact(), "base_url": Exact()},
    hand_worked={"current_year": 2024, "base_url": np.str_("s3://noaa-nws-aorc-v1-1-1km")},
)(_pick_a2_constants)


# ---------------------------------------------------------------------------
# AORC: opening and clipping the yearly stores (lines 50-68)


def _a2_load_negative_values():
    return {
        "latitude": np.array([36.64, 36.69, 36.74, 36.79, 36.84, 36.89, 36.94, 36.99, 37.04], dtype=np.float64),
        "longitude": np.array(
            [-76.78, -76.73, -76.68, -76.63, -76.58, -76.53, -76.48, -76.43, -76.38], dtype=np.float64
        ),
        "gages": np.array(
            [
                [358682.07992523396, 4078850.236943452],
                [359555.4494895311, 4077726.067131708],
            ],
            dtype=np.float64,
        ),
        "crs": "EPSG:32618",
        "years": np.array([1979, 1980], dtype=np.int64),
        "data": np.arange(2 * 9 * 9, dtype=np.float64).reshape(2, 9, 9),
    }


def _a2_load_positive_values():
    return {
        "latitude": np.array([44.80, 44.85, 44.90, 44.95, 45.00, 45.05, 45.10, 45.15, 45.20], dtype=np.float64),
        "longitude": np.array([9.80, 9.85, 9.90, 9.95, 10.00, 10.05, 10.10, 10.15, 10.20], dtype=np.float64),
        "gages": np.array(
            [
                [577626.3202076259, 4983977.723012384],
                [576851.6038543594, 4982857.316239497],
            ],
            dtype=np.float64,
        ),
        "crs": "EPSG:32632",
        "years": np.array([1979, 1980], dtype=np.int64),
        "data": np.arange(2 * 9 * 9, dtype=np.float64).reshape(2, 9, 9) + 1000.0,
    }


def _a2_load_build(values, folder):
    features = [
        {
            "type": "Feature",
            "properties": {"id": index + 1},
            "geometry": {
                "type": "Point",
                "coordinates": [float(values["gages"][index][0]), float(values["gages"][index][1])],
            },
        }
        for index in range(len(values["gages"]))
    ]
    document = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": str(values["crs"])}},
        "features": features,
    }
    shp = io.BytesIO(json.dumps(document).encode("utf-8"))
    years = [int(year) for year in values["years"]]
    for year in years:
        dataset = xr.Dataset(
            {"APCP_surface": (("time", "latitude", "longitude"), np.asarray(values["data"], dtype=np.float64))},
            coords={
                "time": np.array([f"{year}-01-01T00:00:00", f"{year}-01-01T01:00:00"], dtype="datetime64[ns]"),
                "latitude": np.asarray(values["latitude"], dtype=np.float64),
                "longitude": np.asarray(values["longitude"], dtype=np.float64),
            },
        )
        dataset = dataset.rio.write_crs("EPSG:4326")
        dataset["APCP_surface"].attrs["coordinates"] = "spatial_ref"
        dataset.to_zarr(folder / f"{year}.zarr", mode="w")
    stand_ins = StandIns(folder / "_stand_ins")
    for year in years:
        base = folder / f"{year}.zarr"
        for path in sorted(base.rglob("*")):
            if path.is_file():
                key = f"s3://noaa-nws-aorc-v1-1-1km/{year}.zarr/{path.relative_to(base).as_posix()}"
                stand_ins.s3.put(key, path.read_bytes())
    return {"folder": folder, "si": stand_ins, "shp": shp, "years": years}


def _a2_load_prepare(loaded):
    paths = types.ModuleType("_paths")
    vars(paths)["shp_hrsd_gages"] = loaded["shp"]
    return {}, {
        "_paths": paths,
        "_local_utils": types.ModuleType("_local_utils"),
        "s3fs": loaded["si"].s3.s3fs_module(),
    }


def _pick_a2_load_negative(namespace):
    dataset = namespace["load_aorc_rain_data"](1979, 1981, namespace["shp_hrsd_gages"])
    rainrate = dataset["rainrate"].drop_vars("spatial_ref").compute()
    coords = {name: (coord.dims, np.asarray(coord.values)) for name, coord in rainrate.coords.items()}
    clean = xr.DataArray(
        np.asarray(rainrate.values, dtype=np.float64),
        dims=rainrate.dims,
        coords=coords,
        name="rainrate",
    )
    return {"rainrate": clean}


def _pick_a2_load_positive(namespace):
    dataset = namespace["load_aorc_rain_data"](1979, 1981, namespace["shp_hrsd_gages"])
    rainrate = dataset["rainrate"].drop_vars("spatial_ref").compute()
    coords = {name: (coord.dims, np.asarray(coord.values)) for name, coord in rainrate.coords.items()}
    clean = xr.DataArray(
        np.asarray(rainrate.values, dtype=np.float64),
        dims=rainrate.dims,
        coords=coords,
        name="rainrate",
    )
    return {"rainrate": clean}


_decl_a2_load_negative = lift(
    _A2_LOAD,
    supporting=(_A2_CONSTANTS,),
    cases={"negative": Case(values=_a2_load_negative_values, build=_a2_load_build)},
)(_a2_load_prepare)
_decl_a2_load_positive = lift(
    _A2_LOAD,
    supporting=(_A2_CONSTANTS,),
    cases={"positive": Case(values=_a2_load_positive_values, build=_a2_load_build)},
)(_a2_load_prepare)

_A2_NEGATIVE_CLIPPED_DATA = np.arange(2 * 9 * 9, dtype=np.float64).reshape(2, 9, 9)[:, 3:6, 3:6]
_A2_POSITIVE_CLIPPED_DATA = (np.arange(2 * 9 * 9, dtype=np.float64).reshape(2, 9, 9) + 1000.0)[:, 3:6, 3:5]
_A2_NEGATIVE_LAT = [36.79, 36.84, 36.89]
_A2_NEGATIVE_LON = [-76.63, -76.58, -76.53]
_A2_POSITIVE_LAT = [44.95, 45.00, 45.05]
_A2_POSITIVE_LON = [9.95, 10.00]

test_a2_load_negative = equivalence(
    evidence=_evidence(_A2, 50, 68, "AORC yearly stores and buffered clip", "mixed"),
    declaration=_decl_a2_load_negative,
    new=red_on_arrival.new_side(_A2_LOAD),
    case="negative",
    licences={"rainrate": Exact()},
    hand_worked={
        "rainrate": _expected_rainrate(_A2_NEGATIVE_LAT, _A2_NEGATIVE_LON, _A2_NEGATIVE_CLIPPED_DATA, [1979, 1980])
    },
)(_pick_a2_load_negative)
test_a2_load_positive = equivalence(
    evidence=_evidence(_A2, 50, 68, "AORC yearly stores and buffered clip", "mixed"),
    declaration=_decl_a2_load_positive,
    new=red_on_arrival.new_side(_A2_LOAD),
    case="positive",
    licences={"rainrate": Exact()},
    hand_worked={
        "rainrate": _expected_rainrate(
            _A2_POSITIVE_LAT,
            _A2_POSITIVE_LON,
            _A2_POSITIVE_CLIPPED_DATA,
            [1979, 1980],
            converted=False,
        )
    },
)(_pick_a2_load_positive)


# ---------------------------------------------------------------------------
# AORC: the 1979-to-current call (lines 69-71)


def _a2_call_two_years_values():
    return {
        "latitude": np.array([36.64, 36.69, 36.74, 36.79, 36.84, 36.89, 36.94, 36.99, 37.04], dtype=np.float64),
        "longitude": np.array(
            [-76.78, -76.73, -76.68, -76.63, -76.58, -76.53, -76.48, -76.43, -76.38], dtype=np.float64
        ),
        "gages": np.array(
            [
                [358682.07992523396, 4078850.236943452],
                [359555.4494895311, 4077726.067131708],
            ],
            dtype=np.float64,
        ),
        "crs": "EPSG:32618",
        "years": np.array([1979, 1980], dtype=np.int64),
        "end_year": 1981,
        "data": np.arange(2 * 9 * 9, dtype=np.float64).reshape(2, 9, 9),
    }


def _a2_call_three_years_values():
    return {
        "latitude": np.array([44.80, 44.85, 44.90, 44.95, 45.00, 45.05, 45.10, 45.15, 45.20], dtype=np.float64),
        "longitude": np.array([9.80, 9.85, 9.90, 9.95, 10.00, 10.05, 10.10, 10.15, 10.20], dtype=np.float64),
        "gages": np.array(
            [
                [577626.3202076259, 4983977.723012384],
                [576851.6038543594, 4982857.316239497],
            ],
            dtype=np.float64,
        ),
        "crs": "EPSG:32632",
        "years": np.array([1979, 1980, 1981], dtype=np.int64),
        "end_year": 1982,
        "data": np.arange(2 * 9 * 9, dtype=np.float64).reshape(2, 9, 9) + 1000.0,
    }


def _a2_call_build(values, folder):
    features = [
        {
            "type": "Feature",
            "properties": {"id": index + 1},
            "geometry": {
                "type": "Point",
                "coordinates": [float(values["gages"][index][0]), float(values["gages"][index][1])],
            },
        }
        for index in range(len(values["gages"]))
    ]
    document = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": str(values["crs"])}},
        "features": features,
    }
    shp = io.BytesIO(json.dumps(document).encode("utf-8"))
    years = [int(year) for year in values["years"]]
    for year in years:
        dataset = xr.Dataset(
            {"APCP_surface": (("time", "latitude", "longitude"), np.asarray(values["data"], dtype=np.float64))},
            coords={
                "time": np.array([f"{year}-01-01T00:00:00", f"{year}-01-01T01:00:00"], dtype="datetime64[ns]"),
                "latitude": np.asarray(values["latitude"], dtype=np.float64),
                "longitude": np.asarray(values["longitude"], dtype=np.float64),
            },
        )
        dataset = dataset.rio.write_crs("EPSG:4326")
        dataset["APCP_surface"].attrs["coordinates"] = "spatial_ref"
        dataset.to_zarr(folder / f"{year}.zarr", mode="w")
    stand_ins = StandIns(folder / "_stand_ins")
    for year in years:
        base = folder / f"{year}.zarr"
        for path in sorted(base.rglob("*")):
            if path.is_file():
                key = f"s3://noaa-nws-aorc-v1-1-1km/{year}.zarr/{path.relative_to(base).as_posix()}"
                stand_ins.s3.put(key, path.read_bytes())
    return {"folder": folder, "si": stand_ins, "shp": shp, "years": years, "end_year": int(values["end_year"])}


def _a2_call_prepare(loaded):
    return {
        "base_url": "s3://noaa-nws-aorc-v1-1-1km",
        "current_year": int(loaded["end_year"]),
        "shp_hrsd_gages": loaded["shp"],
        "s3fs": loaded["si"].s3.s3fs_module(),
        "xr": xr,
        "gpd": gpd,
    }, {}


def _pick_a2_call_two_years(namespace):
    dataset = namespace["ds_aorc_rainfall_1979_to_now"]
    rainrate = dataset["rainrate"].drop_vars("spatial_ref").compute()
    coords = {name: (coord.dims, np.asarray(coord.values)) for name, coord in rainrate.coords.items()}
    clean = xr.DataArray(
        np.asarray(rainrate.values, dtype=np.float64),
        dims=rainrate.dims,
        coords=coords,
        name="rainrate",
    )
    return {"rainrate": clean}


def _pick_a2_call_three_years(namespace):
    dataset = namespace["ds_aorc_rainfall_1979_to_now"]
    rainrate = dataset["rainrate"].drop_vars("spatial_ref").compute()
    coords = {name: (coord.dims, np.asarray(coord.values)) for name, coord in rainrate.coords.items()}
    clean = xr.DataArray(
        np.asarray(rainrate.values, dtype=np.float64),
        dims=rainrate.dims,
        coords=coords,
        name="rainrate",
    )
    return {"rainrate": clean}


_decl_a2_call_two = lift(
    _A2_CALL,
    supporting=(_A2_LOAD,),
    cases={"two_years": Case(values=_a2_call_two_years_values, build=_a2_call_build)},
)(_a2_call_prepare)
_decl_a2_call_three = lift(
    _A2_CALL,
    supporting=(_A2_LOAD,),
    cases={"three_years": Case(values=_a2_call_three_years_values, build=_a2_call_build)},
)(_a2_call_prepare)

test_a2_call_two_years = equivalence(
    evidence=_evidence(_A2, 69, 71, "AORC 1979 up to current year request", "mixed"),
    declaration=_decl_a2_call_two,
    new=red_on_arrival.new_side(_A2_CALL),
    case="two_years",
    licences={"rainrate": Exact()},
    hand_worked={
        "rainrate": _expected_rainrate(_A2_NEGATIVE_LAT, _A2_NEGATIVE_LON, _A2_NEGATIVE_CLIPPED_DATA, [1979, 1980])
    },
)(_pick_a2_call_two_years)
test_a2_call_three_years = equivalence(
    evidence=_evidence(_A2, 69, 71, "AORC 1979 up to current year request", "mixed"),
    declaration=_decl_a2_call_three,
    new=red_on_arrival.new_side(_A2_CALL),
    case="three_years",
    licences={"rainrate": Exact()},
    hand_worked={
        "rainrate": _expected_rainrate(
            _A2_POSITIVE_LAT,
            _A2_POSITIVE_LON,
            _A2_POSITIVE_CLIPPED_DATA,
            [1979, 1980, 1981],
            converted=False,
        )
    },
)(_pick_a2_call_three_years)


# ---------------------------------------------------------------------------
# CO-OPS: the parameter block (lines 10-74)


def _wl_params_january_values():
    return {"today": "2025-01-02"}


def _wl_params_december_values():
    return {"today": "2024-12-31"}


def _wl_params_build(values, folder):
    day = datetime.date.fromisoformat(str(values["today"]))
    stand_ins = StandIns(folder / "_stand_ins", clock=Clock(day=day))
    return {"folder": folder, "si": stand_ins, "today": day}


def _wl_params_prepare(loaded):
    si = loaded["si"]
    return {}, {
        "_paths": types.ModuleType("_paths"),
        "noaa_coops": si.tide.module(),
        **si.clock.stand_ins(),
    }


def _pick_wl_params_january(namespace):
    return {
        "sta_id": np.str_(namespace["sta_id"]),
        "record_start": np.str_(namespace["record_start"]),
        "begin_year": namespace["begin_year"],
        "end_year": namespace["end_year"],
        "end_md": np.str_(namespace["end_md"]),
        "years": np.asarray(namespace["years"], dtype=np.int64),
        "prods": np.asarray([str(item) for item in namespace["prods"][:4]], dtype=str),
        "datum": np.str_(namespace["datum"]),
        "units": np.str_(namespace["units"]),
        "time_zone": np.str_(namespace["time_zone"]),
        "lat": namespace["lat"],
        "lon": namespace["lon"],
    }


def _pick_wl_params_december(namespace):
    return {
        "sta_id": np.str_(namespace["sta_id"]),
        "record_start": np.str_(namespace["record_start"]),
        "begin_year": namespace["begin_year"],
        "end_year": namespace["end_year"],
        "end_md": np.str_(namespace["end_md"]),
        "years": np.asarray(namespace["years"], dtype=np.int64),
        "prods": np.asarray([str(item) for item in namespace["prods"][:4]], dtype=str),
        "datum": np.str_(namespace["datum"]),
        "units": np.str_(namespace["units"]),
        "time_zone": np.str_(namespace["time_zone"]),
        "lat": namespace["lat"],
        "lon": namespace["lon"],
    }


# The script lists eight products and requests the first four.
_PRODS = np.asarray(["water_level", "predictions", "hourly_height", "high_low"], dtype=str)


def _wl_params_expected(end_year: int, end_md: str):
    return {
        "sta_id": np.str_("8638610"),
        "record_start": np.str_("19270701"),
        "begin_year": 1927,
        "end_year": end_year,
        "end_md": np.str_(end_md),
        "years": np.arange(1927, end_year + 1, 1, dtype=np.int64),
        "prods": _PRODS,
        "datum": np.str_("NAVD"),
        "units": np.str_("english"),
        "time_zone": np.str_("lst"),
        "lat": 36.9464,
        "lon": -76.3303,
    }


_decl_wl_params_january = lift(
    _WL_PARAMS,
    cases={"january": Case(values=_wl_params_january_values, build=_wl_params_build)},
)(_wl_params_prepare)
_decl_wl_params_december = lift(
    _WL_PARAMS,
    cases={"december": Case(values=_wl_params_december_values, build=_wl_params_build)},
)(_wl_params_prepare)
_WL_PARAM_OUTPUTS = (
    "sta_id",
    "record_start",
    "begin_year",
    "end_year",
    "end_md",
    "years",
    "prods",
    "datum",
    "units",
    "time_zone",
    "lat",
    "lon",
)
test_wl_params_january = equivalence(
    evidence=_evidence(_A_WL, 10, 74, "CO-OPS station parameters and year window", "mixed"),
    declaration=_decl_wl_params_january,
    new=red_on_arrival.new_side(_WL_PARAMS),
    case="january",
    licences=dict.fromkeys(_WL_PARAM_OUTPUTS, Exact()),
    hand_worked=_wl_params_expected(2025, "0102"),
    right=_right({"prods": np.asarray(_SUPPORTED, dtype=str)}),
)(_pick_wl_params_january)
test_wl_params_december = equivalence(
    evidence=_evidence(_A_WL, 10, 74, "CO-OPS station parameters and year window", "mixed"),
    declaration=_decl_wl_params_december,
    new=red_on_arrival.new_side(_WL_PARAMS),
    case="december",
    licences=dict.fromkeys(_WL_PARAM_OUTPUTS, Exact()),
    hand_worked=_wl_params_expected(2024, "1231"),
    right=_right({"prods": np.asarray(_SUPPORTED, dtype=str)}),
)(_pick_wl_params_december)


# ---------------------------------------------------------------------------
# CO-OPS: one station read with four independent product failures (lines 75-122)


def _wl_data_ok_values():
    return {"today": "2025-01-02", "fail": []}


def _wl_data_fail_values():
    return {"today": "2025-01-02", "fail": ["water_level", "predictions", "hourly_height", "high_low"]}


def _wl_data_build(values, folder):
    day = datetime.date.fromisoformat(str(values["today"]))
    stand_ins = StandIns(folder / "_stand_ins", clock=Clock(day=day))
    return {"folder": folder, "si": stand_ins, "fail": list(values["fail"])}


def _wl_data_prepare(loaded):
    si = loaded["si"]
    module = si.tide.module()
    request_log = si.tide.requests
    vars(module)["request_log"] = request_log
    failing = list(loaded["fail"])
    if failing:
        station = module.Station

        class FailingStation:
            def __init__(self, station_id, **options):
                self._inner = station(station_id, **options)

            @property
            def lat_lon(self):
                return self._inner.lat_lon

            def get_data(self, **options):
                product = options.get("product")
                if product in failing:
                    request_log.append(
                        TideRequest(
                            station=str(self._inner.id),
                            product=str(product),
                            begin_date=str(options.get("begin_date")),
                            end_date=str(options.get("end_date")),
                            datum=options.get("datum"),
                            units=options.get("units"),
                            time_zone=options.get("time_zone"),
                        )
                    )
                    raise OSError("stand-in refused " + str(product))
                return self._inner.get_data(**options)

        module.Station = FailingStation
    return {}, {
        "_paths": types.ModuleType("_paths"),
        "noaa_coops": module,
        **si.clock.stand_ins(),
    }


def _pick_wl_data_ok(namespace):
    result = namespace["dwnld_data"](
        namespace["sta"], namespace["record_start"], str(namespace["end_year"]) + namespace["end_md"]
    )
    outputs = {}
    for name, frame in zip(("water_level", "predictions", "hourly_height", "high_low"), result[:4], strict=True):
        outputs[name + "_values"] = np.asarray(frame["v"].to_numpy(), dtype=np.float64)
        outputs[name + "_index"] = np.asarray(frame.index.to_numpy(), dtype="datetime64[ns]")
    outputs["errors"] = np.str_("; ".join(result[4]))
    outputs["requests"] = np.str_(
        "\n".join(
            f"{item.station}|{item.product}|{item.begin_date}|{item.end_date}|{item.datum}|{item.units}|{item.time_zone}"
            for item in namespace["nc"].request_log
        )
    )
    return outputs


def _pick_wl_data_fail(namespace):
    result = namespace["dwnld_data"](
        namespace["sta"], namespace["record_start"], str(namespace["end_year"]) + namespace["end_md"]
    )
    counts = np.asarray([0 if frame is None else 1 for frame in result[:4]], dtype=np.int64)
    return {
        "counts": counts,
        "errors": np.str_("; ".join(result[4])),
        "requests": np.str_(
            "\n".join(
                f"{item.station}|{item.product}|{item.begin_date}|{item.end_date}|{item.datum}|{item.units}|{item.time_zone}"
                for item in namespace["nc"].request_log
            )
        ),
    }


_WL_PRODUCTS = ("water_level", "predictions", "hourly_height", "high_low")


def _wl_data_expected_ok(begins: list[str]):
    expected = {}
    for product in _WL_PRODUCTS:
        expected[product + "_values"] = _tide_values_for(begins, product)
        expected[product + "_index"] = _tide_index(begins)
    expected["errors"] = np.str_("")
    expected["requests"] = _co_ops_requests([("19270701", "20250102")])
    return expected


def _wl_data_expected_fail():
    messages = [f"{product} failed to download. Error: stand-in refused {product}" for product in _WL_PRODUCTS]
    return {
        "counts": np.asarray([0, 0, 0, 0], dtype=np.int64),
        "errors": np.str_("; ".join(messages)),
        "requests": _co_ops_requests([("19270701", "20250102")]),
    }


def _wl_data_right_ok():
    return {
        "high_low_values": np.array([], dtype=np.float64),
        "high_low_index": np.array([], dtype="datetime64[ns]"),
        "requests": _co_ops_requests([("19270701", "20250102")], _SUPPORTED),
    }


def _wl_data_right_fail():
    messages = [f"{product} failed to download. Error: stand-in refused {product}" for product in _SUPPORTED]
    return {
        "errors": np.str_("; ".join(messages)),
        "requests": _co_ops_requests([("19270701", "20250102")], _SUPPORTED),
    }


_WL_DATA_OK_OUTPUTS = tuple(name for product in _WL_PRODUCTS for name in (product + "_values", product + "_index")) + (
    "errors",
    "requests",
)
_WL_DATA_FAIL_OUTPUTS = ("counts", "errors", "requests")

_decl_wl_data_ok = lift(
    _WL_DATA,
    supporting=(_WL_PARAMS,),
    cases={"all_ok": Case(values=_wl_data_ok_values, build=_wl_data_build)},
)(_wl_data_prepare)
_decl_wl_data_fail = lift(
    _WL_DATA,
    supporting=(_WL_PARAMS,),
    cases={"all_fail": Case(values=_wl_data_fail_values, build=_wl_data_build)},
)(_wl_data_prepare)
test_wl_data_ok = equivalence(
    evidence=_evidence(_A_WL, 75, 122, "four independent CO-OPS product reads", "mixed"),
    declaration=_decl_wl_data_ok,
    new=red_on_arrival.new_side(_WL_DATA),
    case="all_ok",
    licences=dict.fromkeys(_WL_DATA_OK_OUTPUTS, Exact()),
    hand_worked=_wl_data_expected_ok(["1927-07-01"]),
    right=_right(_wl_data_right_ok()),
)(_pick_wl_data_ok)
test_wl_data_fail = equivalence(
    evidence=_evidence(_A_WL, 75, 122, "four independent CO-OPS product reads", "mixed"),
    declaration=_decl_wl_data_fail,
    new=red_on_arrival.new_side(_WL_DATA),
    case="all_fail",
    licences=dict.fromkeys(_WL_DATA_FAIL_OUTPUTS, Exact()),
    hand_worked=_wl_data_expected_fail(),
    right=_right(_wl_data_right_fail()),
)(_pick_wl_data_fail)


# ---------------------------------------------------------------------------
# CO-OPS: the year-by-year download loop (lines 123-206)


def _wl_loop_two_years_values():
    return {"today": "1928-01-02", "fail": []}


def _wl_loop_three_errors_values():
    return {"today": "1927-12-31", "fail": ["water_level", "hourly_height", "high_low"]}


def _wl_loop_one_error_values():
    return {"today": "1927-12-31", "fail": ["water_level"]}


_decl_wl_loop_two_years = lift(
    _WL_LOOP,
    supporting=(_WL_PARAMS, _WL_DATA),
    cases={"two_years_ok": Case(values=_wl_loop_two_years_values, build=_wl_data_build)},
)(_wl_data_prepare)
_decl_wl_loop_three_errors = lift(
    _WL_LOOP,
    supporting=(_WL_PARAMS, _WL_DATA),
    cases={"one_year_three_errors": Case(values=_wl_loop_three_errors_values, build=_wl_data_build)},
)(_wl_data_prepare)
_decl_wl_loop_one_error = lift(
    _WL_LOOP,
    supporting=(_WL_PARAMS, _WL_DATA),
    cases={"one_year_one_error": Case(values=_wl_loop_one_error_values, build=_wl_data_build)},
)(_wl_data_prepare)


def _pick_wl_loop_two_years(namespace):
    outputs = {}
    counts = []
    for key, name in (
        ("lst_dfs_wl", "water_level"),
        ("lst_dfs_tide_pred", "predictions"),
        ("lst_dfs_hourly_height", "hourly_height"),
        ("lst_dfs_high_low", "high_low"),
    ):
        frames = namespace[key]
        counts.append(len(frames))
        parts = [np.asarray(frame["v"].to_numpy(), dtype=np.float64) for frame in frames]
        outputs[name + "_values"] = np.concatenate(parts)
    outputs["counts"] = np.asarray(counts, dtype=np.int64)
    outputs["problems"] = np.str_("; ".join(str(problem) for problem in namespace["lst_problems"]))
    outputs["requests"] = np.str_(
        "\n".join(
            f"{item.station}|{item.product}|{item.begin_date}|{item.end_date}|{item.datum}|{item.units}|{item.time_zone}"
            for item in namespace["nc"].request_log
        )
    )
    return outputs


def _pick_wl_loop_three_errors(namespace):
    frames = namespace["lst_dfs_tide_pred"]
    parts = [np.asarray(frame["v"].to_numpy(), dtype=np.float64) for frame in frames]
    counts = [
        len(namespace["lst_dfs_wl"]),
        len(namespace["lst_dfs_tide_pred"]),
        len(namespace["lst_dfs_hourly_height"]),
        len(namespace["lst_dfs_high_low"]),
    ]
    return {
        "predictions_values": np.concatenate(parts),
        "counts": np.asarray(counts, dtype=np.int64),
        "problems": np.str_("; ".join(str(problem) for problem in namespace["lst_problems"])),
        "requests": np.str_(
            "\n".join(
                f"{item.station}|{item.product}|{item.begin_date}|{item.end_date}|{item.datum}|{item.units}|{item.time_zone}"
                for item in namespace["nc"].request_log
            )
        ),
    }


def _wl_loop_expected_two_years(begins: list[str]):
    return {
        "water_level_values": _tide_values_for(begins, "water_level"),
        "predictions_values": _tide_values_for(begins, "predictions"),
        "hourly_height_values": _tide_values_for(begins, "hourly_height"),
        "high_low_values": _tide_values_for(begins, "high_low"),
        "counts": np.asarray([3, 3, 3, 3], dtype=np.int64),
        "problems": np.str_("none; none"),
        "requests": _co_ops_requests([("19261231", "19270101"), ("19270701", "19271231"), ("19280101", "19280102")]),
    }


def _wl_loop_expected_three_errors(begins: list[str]):
    return {
        "predictions_values": _tide_values_for(begins, "predictions"),
        "counts": np.asarray([0, 2, 0, 0], dtype=np.int64),
        "problems": np.str_("none"),
        "requests": _co_ops_requests([("19261231", "19270101"), ("19270701", "19271231")]),
    }


def _wl_loop_expected_one_error(begins: list[str]):
    return {
        "predictions_values": _tide_values_for(begins, "predictions"),
        "hourly_height_values": _tide_values_for(begins, "hourly_height"),
        "high_low_values": _tide_values_for(begins, "high_low"),
        "counts": np.asarray([0, 2, 2, 2], dtype=np.int64),
        "problems": np.str_("none"),
        "requests": _co_ops_requests([("19261231", "19270101"), ("19270701", "19271231")]),
    }


def _wl_loop_right(calls: list[tuple[str, str]], counts: list[int]):
    return {
        "high_low_values": np.array([], dtype=np.float64),
        "counts": np.asarray(counts, dtype=np.int64),
        "requests": _co_ops_requests(calls, _SUPPORTED),
    }


_WL_LOOP_TWO_OUTPUTS = (
    "water_level_values",
    "predictions_values",
    "hourly_height_values",
    "high_low_values",
    "counts",
    "problems",
    "requests",
)
_WL_LOOP_FAIL_OUTPUTS = ("predictions_values", "counts", "problems", "requests")


def _pick_wl_loop_one_error(namespace):
    frames = namespace["lst_dfs_tide_pred"]
    predictions = np.concatenate([np.asarray(frame["v"].to_numpy(), dtype=np.float64) for frame in frames])
    hourly_frames = namespace["lst_dfs_hourly_height"]
    hourly = np.concatenate([np.asarray(frame["v"].to_numpy(), dtype=np.float64) for frame in hourly_frames])
    low_frames = namespace["lst_dfs_high_low"]
    high_low = np.concatenate([np.asarray(frame["v"].to_numpy(), dtype=np.float64) for frame in low_frames])
    counts = [
        len(namespace["lst_dfs_wl"]),
        len(namespace["lst_dfs_tide_pred"]),
        len(namespace["lst_dfs_hourly_height"]),
        len(namespace["lst_dfs_high_low"]),
    ]
    return {
        "predictions_values": predictions,
        "hourly_height_values": hourly,
        "high_low_values": high_low,
        "counts": np.asarray(counts, dtype=np.int64),
        "problems": np.str_("; ".join(str(problem) for problem in namespace["lst_problems"])),
        "requests": np.str_(
            "\n".join(
                f"{item.station}|{item.product}|{item.begin_date}|{item.end_date}|{item.datum}|{item.units}|{item.time_zone}"
                for item in namespace["nc"].request_log
            )
        ),
    }


_WL_LOOP_ONE_OUTPUTS = (
    "predictions_values",
    "hourly_height_values",
    "high_low_values",
    "counts",
    "problems",
    "requests",
)

test_wl_loop_two_years = equivalence(
    evidence=_evidence(_A_WL, 123, 206, "CO-OPS year-by-year download loop", "mixed"),
    declaration=_decl_wl_loop_two_years,
    new=red_on_arrival.new_side(_WL_LOOP),
    case="two_years_ok",
    licences=dict.fromkeys(_WL_LOOP_TWO_OUTPUTS, Exact()),
    hand_worked=_wl_loop_expected_two_years(["1926-12-31", "1927-07-01", "1928-01-01"]),
    right=_right(
        _wl_loop_right([("19261231", "19270101"), ("19270701", "19271231"), ("19280101", "19280102")], [3, 3, 3, 0])
    ),
)(_pick_wl_loop_two_years)
test_wl_loop_three_errors = equivalence(
    evidence=_evidence(_A_WL, 123, 206, "CO-OPS year-by-year download loop", "mixed"),
    declaration=_decl_wl_loop_three_errors,
    new=red_on_arrival.new_side(_WL_LOOP),
    case="one_year_three_errors",
    licences=dict.fromkeys(_WL_LOOP_FAIL_OUTPUTS, Exact()),
    hand_worked=_wl_loop_expected_three_errors(["1926-12-31", "1927-07-01"]),
    right=_right(_wl_loop_right([("19261231", "19270101"), ("19270701", "19271231")], [0, 2, 0, 0])),
)(_pick_wl_loop_three_errors)
test_wl_loop_one_error = equivalence(
    evidence=_evidence(_A_WL, 123, 206, "CO-OPS year-by-year download loop", "mixed"),
    declaration=_decl_wl_loop_one_error,
    new=red_on_arrival.new_side(_WL_LOOP),
    case="one_year_one_error",
    licences=dict.fromkeys(_WL_LOOP_ONE_OUTPUTS, Exact()),
    hand_worked=_wl_loop_expected_one_error(["1926-12-31", "1927-07-01"]),
    right=_right(_wl_loop_right([("19261231", "19270101"), ("19270701", "19271231")], [0, 2, 2, 0])),
)(_pick_wl_loop_one_error)


# ---------------------------------------------------------------------------
# Shell script rows: stand-in programs, a project directories file and a fixed clock


def _aa_2001_values():
    return {"array_task": 1}


def _aa_2011_values():
    return {"array_task": 11}


def _aa_build(values, folder):
    text = (
        "#!/bin/bash\n"
        "declare -A assar_dirs\n"
        f'assar_dirs[repo]="{folder}/repo/"\n'
        'assar_dirs[hpc_data]=${assar_dirs[repo]}"data/"\n'
        'assar_dirs[raw_nssl]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_nssl/"\n'
        'assar_dirs[raw_mrms]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_mesonet/"\n'
        'assar_dirs[raw_aorc]=${assar_dirs[hpc_data]}"raw_data/raw_data/aorc/"\n'
    )
    (folder / "__directories.sh").write_text(text, encoding="utf-8")
    stand_ins = StandIns(folder / "_stand_ins")
    return {"folder": folder, "si": stand_ins, "array_task": int(values["array_task"])}


def _prepare_shell_task(loaded):
    return {
        "PATH": loaded["si"].path,
        "SLURM_ARRAY_TASK_ID": str(loaded["array_task"]),
    }, {}


def _pick_aa_2001(namespace):
    folder = namespace["folder"]
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    addresses = [str(r["address"]) for r in requests if r.get("program") == "wget" and r.get("address") is not None]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_nssl"
    files = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file()) if raw.is_dir() else []
    return {
        "addresses": np.str_("\n".join(addresses)),
        "files": np.str_("\n".join(files)),
    }


def _pick_aa_2011(namespace):
    folder = namespace["folder"]
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    addresses = [str(r["address"]) for r in requests if r.get("program") == "wget" and r.get("address") is not None]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_nssl"
    files = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file()) if raw.is_dir() else []
    return {
        "addresses": np.str_("\n".join(addresses)),
        "files": np.str_("\n".join(files)),
    }


_decl_aa_2001 = lift(
    _AA_KEY,
    supporting=(_UTILS,),
    cases={"year_2001": Case(values=_aa_2001_values, build=_aa_build)},
)(_prepare_shell_task)
_decl_aa_2011 = lift(
    _AA_KEY,
    supporting=(_UTILS,),
    cases={"year_2011": Case(values=_aa_2011_values, build=_aa_build)},
)(_prepare_shell_task)
_AA_OUTPUTS = ("addresses", "files")
_AA_URL = "https://griffin-objstore.opensciencedatacloud.org/noaa-mrms-reanalysis/MRMS_PrecipRate_{}.tar"

test_aa_download_2001 = _script_test(
    _pick_aa_2001,
    evidence=_evidence(_AA, 1, 36, "MRMS NSSL yearly reanalysis download", "mixed"),
    declaration=_decl_aa_2001,
    new=red_on_arrival.new_side(_AA_KEY),
    case="year_2001",
    licences=dict.fromkeys(_AA_OUTPUTS, Exact()),
    hand_worked={
        "addresses": np.str_(_AA_URL.format("2001")),
        "files": np.str_("MRMS_PrecipRate_2001/MRMS_PrecipRate_2001.txt"),
    },
)
test_aa_download_2011 = _script_test(
    _pick_aa_2011,
    evidence=_evidence(_AA, 1, 36, "MRMS NSSL yearly reanalysis download", "mixed"),
    declaration=_decl_aa_2011,
    new=red_on_arrival.new_side(_AA_KEY),
    case="year_2011",
    licences=dict.fromkeys(_AA_OUTPUTS, Exact()),
    hand_worked={
        "addresses": np.str_(_AA_URL.format("2011")),
        "files": np.str_("MRMS_PrecipRate_2011/MRMS_PrecipRate_2011.txt"),
    },
)


def _ab_values():
    return {
        "array_task": 105,
        "files": [
            "MRMS_PrecipRate_20010415-000000.grib2.gz",
            "MRMS_PrecipRate_20010416-000000.grib2.gz",
            "MRMS_PrecipRate_20040414-000000.grib2.gz",
            "MRMS_PrecipRate_20040415-000000.grib2.gz",
            "MRMS_PrecipRate_20110415-010000.grib2.gz",
        ],
    }


def _ab_build(values, folder):
    text = (
        "#!/bin/bash\n"
        "declare -A assar_dirs\n"
        f'assar_dirs[repo]="{folder}/repo/"\n'
        'assar_dirs[hpc_data]=${assar_dirs[repo]}"data/"\n'
        'assar_dirs[raw_nssl]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_nssl/"\n'
        'assar_dirs[raw_mrms]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_mesonet/"\n'
        'assar_dirs[raw_aorc]=${assar_dirs[hpc_data]}"raw_data/raw_data/aorc/"\n'
    )
    (folder / "__directories.sh").write_text(text, encoding="utf-8")
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_nssl"
    raw.mkdir(parents=True, exist_ok=True)
    for name in values["files"]:
        # A real packed file, with no time in its header, so that the two builds hold equal bytes.
        (raw / str(name)).write_bytes(gzip.compress(f"stand-in grib payload of {name}\n".encode(), mtime=0))
    stand_ins = StandIns(folder / "_stand_ins")
    return {"folder": folder, "si": stand_ins, "array_task": int(values["array_task"])}


def _pick_ab(namespace):
    folder = namespace["folder"]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_nssl"
    files = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file()) if raw.is_dir() else []
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    gunzipped = []
    for request in requests:
        if request.get("program") == "gunzip":
            arguments = request.get("arguments") or []
            if arguments:
                gunzipped.append(str(arguments[0]))
    content = [f"{name}:{hashlib.sha256((raw / name).read_bytes()).hexdigest()}" for name in files]
    return {
        "files": np.str_("\n".join(files)),
        "gunzipped": np.str_("\n".join(gunzipped)),
        "content": np.str_("\n".join(content)),
    }


def _ab_content(*unpacked: str):
    lines = []
    for name in (
        "MRMS_PrecipRate_20010415-000000.grib2",
        "MRMS_PrecipRate_20010416-000000.grib2",
        "MRMS_PrecipRate_20040414-000000.grib2",
        "MRMS_PrecipRate_20040415-000000.grib2",
        "MRMS_PrecipRate_20110415-010000.grib2",
    ):
        payload = f"stand-in grib payload of {name}.gz\n".encode()
        if name in unpacked:
            lines.append(f"{name}:{hashlib.sha256(payload).hexdigest()}")
        else:
            packed = gzip.compress(payload, mtime=0)
            lines.append(f"{name}.gz:{hashlib.sha256(packed).hexdigest()}")
    return np.str_("\n".join(lines))


_decl_ab = lift(
    _AB_KEY,
    supporting=(_UTILS,),
    cases={"day_105": Case(values=_ab_values, build=_ab_build)},
)(_prepare_shell_task)
_AB_OUTPUTS = ("files", "gunzipped", "content")

test_ab_unzip = _script_test(
    _pick_ab,
    evidence=_evidence(_AB, 1, 52, "MRMS NSSL daily grib decompression", "mixed"),
    declaration=_decl_ab,
    new=red_on_arrival.new_side(_AB_KEY),
    case="day_105",
    licences=dict.fromkeys(_AB_OUTPUTS, Exact()),
    hand_worked={
        "files": np.str_(
            "MRMS_PrecipRate_20010415-000000.grib2\n"
            "MRMS_PrecipRate_20010416-000000.grib2.gz\n"
            "MRMS_PrecipRate_20040414-000000.grib2\n"
            "MRMS_PrecipRate_20040415-000000.grib2.gz\n"
            "MRMS_PrecipRate_20110415-010000.grib2"
        ),
        "gunzipped": np.str_(
            "MRMS_PrecipRate_20010415-000000.grib2.gz\n"
            "MRMS_PrecipRate_20040414-000000.grib2.gz\n"
            "MRMS_PrecipRate_20110415-010000.grib2.gz"
        ),
        "content": _ab_content(
            "MRMS_PrecipRate_20010415-000000.grib2",
            "MRMS_PrecipRate_20040414-000000.grib2",
            "MRMS_PrecipRate_20110415-010000.grib2",
        ),
    },
)


def _c_before_values():
    return {"array_task": 62, "existing": [], "today": "2025-01-02"}


def _c_processed_values():
    return {
        "array_task": 275,
        "existing": ["MRMS_PrecipRate_20241001-000000.grib2"],
        "today": "2025-01-02",
    }


def _c_first_day_values():
    return {"array_task": 271, "existing": [], "today": "2025-01-02"}


def _c_today_values():
    return {"array_task": 275, "existing": [], "today": "2024-10-01"}


def _c_build(values, folder):
    text = (
        "#!/bin/bash\n"
        "declare -A assar_dirs\n"
        f'assar_dirs[repo]="{folder}/repo/"\n'
        'assar_dirs[hpc_data]=${assar_dirs[repo]}"data/"\n'
        'assar_dirs[raw_nssl]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_nssl/"\n'
        'assar_dirs[raw_mrms]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_mesonet/"\n'
        'assar_dirs[raw_aorc]=${assar_dirs[hpc_data]}"raw_data/raw_data/aorc/"\n'
    )
    (folder / "__directories.sh").write_text(text, encoding="utf-8")
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_mesonet"
    raw.mkdir(parents=True, exist_ok=True)
    for name in values["existing"]:
        (raw / str(name)).write_bytes(b"existing mesonet payload\n")
    day = datetime.date.fromisoformat(str(values["today"]))
    stand_ins = StandIns(folder / "_stand_ins", clock=Clock(day=day))
    return {"folder": folder, "si": stand_ins, "array_task": int(values["array_task"])}


def _pick_c_before(namespace):
    folder = namespace["folder"]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_mesonet"
    hours = []
    if raw.is_dir():
        for path in sorted(raw.glob("*.grib2")):
            stamp = path.stem.removeprefix("MRMS_PrecipRate_")
            hours.append(datetime.datetime.strptime(stamp, "%Y%m%d-%H%M%S").strftime("%Y-%m-%dT%H:%M"))
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    addresses = [str(r["address"]) for r in requests if r.get("program") == "wget" and r.get("address") is not None]
    skipped = []
    downloaded = []
    for line in str(namespace["stdout"]).splitlines():
        if "was not downloaded because it already exists locally" in line:
            skipped.append(line.split("'")[1])
        elif "was downloaded and unzipped" in line:
            downloaded.append(line.split("'")[1])
    return {
        "addresses": np.str_("\n".join(addresses)),
        "data_hours": np.str_("\n".join(hours)),
        "skipped": np.str_("\n".join(skipped)),
        "downloaded": np.str_("\n".join(downloaded)),
    }


def _pick_c_processed(namespace):
    folder = namespace["folder"]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_mesonet"
    hours = []
    if raw.is_dir():
        for path in sorted(raw.glob("*.grib2")):
            stamp = path.stem.removeprefix("MRMS_PrecipRate_")
            hours.append(datetime.datetime.strptime(stamp, "%Y%m%d-%H%M%S").strftime("%Y-%m-%dT%H:%M"))
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    addresses = [str(r["address"]) for r in requests if r.get("program") == "wget" and r.get("address") is not None]
    skipped = []
    downloaded = []
    for line in str(namespace["stdout"]).splitlines():
        if "was not downloaded because it already exists locally" in line:
            skipped.append(line.split("'")[1])
        elif "was downloaded and unzipped" in line:
            downloaded.append(line.split("'")[1])
    return {
        "addresses": np.str_("\n".join(addresses)),
        "data_hours": np.str_("\n".join(hours)),
        "skipped": np.str_("\n".join(skipped)),
        "downloaded": np.str_("\n".join(downloaded)),
    }


_decl_c_before = lift(
    _C_KEY,
    supporting=(_UTILS,),
    cases={"outside_window": Case(values=_c_before_values, build=_c_build)},
)(_prepare_shell_task)
_decl_c_processed = lift(
    _C_KEY,
    supporting=(_UTILS,),
    cases={"processed_with_existing": Case(values=_c_processed_values, build=_c_build)},
)(_prepare_shell_task)
_decl_c_first_day = lift(
    _C_KEY,
    supporting=(_UTILS,),
    cases={"first_download_day": Case(values=_c_first_day_values, build=_c_build)},
)(_prepare_shell_task)
_decl_c_today = lift(
    _C_KEY,
    supporting=(_UTILS,),
    cases={"today_excluded": Case(values=_c_today_values, build=_c_build)},
)(_prepare_shell_task)
_C_OUTPUTS = ("addresses", "data_hours", "skipped", "downloaded")

test_c_download_before = _script_test(
    _pick_c_before,
    evidence=_evidence(_C, 1, 102, "MRMS mesonet daily listing and download", "mixed"),
    declaration=_decl_c_before,
    new=red_on_arrival.new_side(_C_KEY),
    case="outside_window",
    licences=dict.fromkeys(_C_OUTPUTS, Exact()),
    hand_worked={
        "addresses": np.str_(""),
        "data_hours": np.str_(""),
        "skipped": np.str_(""),
        "downloaded": np.str_(""),
    },
)
test_c_download_processed = _script_test(
    _pick_c_processed,
    evidence=_evidence(_C, 1, 102, "MRMS mesonet daily listing and download", "mixed"),
    declaration=_decl_c_processed,
    new=red_on_arrival.new_side(_C_KEY),
    case="processed_with_existing",
    licences=dict.fromkeys(_C_OUTPUTS, Exact()),
    hand_worked={
        "addresses": np.str_(
            "https://mtarchive.geol.iastate.edu/2024/10/01/mrms/ncep/PrecipRate/\n"
            "https://mtarchive.geol.iastate.edu/2024/10/01/mrms/ncep/PrecipRate/"
            "MRMS_PrecipRate_20241001-010000.grib2.gz"
        ),
        "data_hours": np.str_("2024-10-01T00:00\n2024-10-01T01:00"),
        "skipped": np.str_("MRMS_PrecipRate_20241001-000000.grib2.gz"),
        "downloaded": np.str_("MRMS_PrecipRate_20241001-010000.grib2.gz"),
    },
)
test_c_download_first_day = _script_test(
    _pick_c_processed,
    evidence=_evidence(_C, 1, 102, "MRMS mesonet daily listing and download", "mixed"),
    declaration=_decl_c_first_day,
    new=red_on_arrival.new_side(_C_KEY),
    case="first_download_day",
    licences=dict.fromkeys(_C_OUTPUTS, Exact()),
    hand_worked={
        "addresses": np.str_(
            "https://mtarchive.geol.iastate.edu/2024/09/27/mrms/ncep/PrecipRate/\n"
            "https://mtarchive.geol.iastate.edu/2024/09/27/mrms/ncep/PrecipRate/"
            "MRMS_PrecipRate_20240927-000000.grib2.gz\n"
            "https://mtarchive.geol.iastate.edu/2024/09/27/mrms/ncep/PrecipRate/"
            "MRMS_PrecipRate_20240927-010000.grib2.gz"
        ),
        "data_hours": np.str_("2024-09-27T00:00\n2024-09-27T01:00"),
        "skipped": np.str_(""),
        "downloaded": np.str_("MRMS_PrecipRate_20240927-000000.grib2.gz\nMRMS_PrecipRate_20240927-010000.grib2.gz"),
    },
)
test_c_download_today = _script_test(
    _pick_c_before,
    evidence=_evidence(_C, 1, 102, "MRMS mesonet daily listing and download", "mixed"),
    declaration=_decl_c_today,
    new=red_on_arrival.new_side(_C_KEY),
    case="today_excluded",
    licences=dict.fromkeys(_C_OUTPUTS, Exact()),
    hand_worked={
        "addresses": np.str_(""),
        "data_hours": np.str_(""),
        "skipped": np.str_(""),
        "downloaded": np.str_(""),
    },
)


def _d_first_values():
    return {"array_task": 1, "year": 2024}


def _d_second_values():
    return {"array_task": 2, "year": 2025}


def _d_build(values, folder):
    def _d_year(year: int) -> dict[str, bytes]:
        """Two days of a year store: descriptions, coordinates, rainfall parts and one other variable."""

        def array(shape, chunks):
            return {"shape": shape, "chunks": chunks}

        metadata = {
            "time/.zattrs": {"reference_date": f"{year}.01.01 00:00:00 UTC"},
            "time/.zarray": array([48], [48]),
            "latitude/.zarray": array([4], [4]),
            "longitude/.zarray": array([4], [4]),
            "APCP_surface/.zarray": array([48, 4, 4], [24, 2, 4]),
        }
        names = [".zattrs", ".zgroup", "latitude/.zarray", "latitude/0", "longitude/0", "time/0"]
        names += ["APCP_surface/.zarray", "APCP_surface/.zattrs", "TMP_2maboveground/0.0.0"]
        names += [f"APCP_surface/{time}.{row}.0" for time in (0, 1) for row in (0, 1)]
        files = dict.fromkeys(names, b'{"stand-in": true}')
        files[".zmetadata"] = json.dumps({"metadata": metadata}).encode("utf-8")
        return files

    text = (
        "#!/bin/bash\n"
        "declare -A assar_dirs\n"
        f'assar_dirs[repo]="{folder}/repo/"\n'
        'assar_dirs[hpc_data]=${assar_dirs[repo]}"data/"\n'
        'assar_dirs[raw_nssl]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_nssl/"\n'
        'assar_dirs[raw_mrms]=${assar_dirs[hpc_data]}"raw_data/raw_data/mrms_grib_mesonet/"\n'
        'assar_dirs[raw_aorc]=${assar_dirs[hpc_data]}"raw_data/raw_data/aorc/"\n'
    )
    (folder / "__directories.sh").write_text(text, encoding="utf-8")
    year = int(values["year"])
    stand_ins = StandIns(folder / "_stand_ins")
    for name, content in _d_year(year).items():
        stand_ins.s3.put(f"noaa-nws-aorc-v1-1-1km/{year}.zarr/{name}", content)
    outputs = folder / "_outputs" / "aorc"
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "old.out").write_text("old\n", encoding="utf-8")
    (outputs / "999_live.out").write_text("live\n", encoding="utf-8")
    return {"folder": folder, "si": stand_ins, "array_task": int(values["array_task"])}


def _prepare_d_task(loaded):
    return {
        "PATH": loaded["si"].path,
        "SLURM_ARRAY_TASK_ID": str(loaded["array_task"]),
        "SLURM_JOB_NAME": "aorc",
        "SLURM_JOB_ID": "999",
        "dir_outs": "./_outputs/",
    }, {}


def _pick_d_first(namespace):
    folder = namespace["folder"]
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    addresses = [str(r["address"]) for r in requests if r.get("program") == "aws" and r.get("address") is not None]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "aorc"
    files = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file()) if raw.is_dir() else []
    # Compared: the stores asked and the rainfall parts. The script also takes the rest of the year.
    return {
        "addresses": np.str_("\n".join(dict.fromkeys(addresses))),
        "files": np.str_("\n".join(name for name in files if re.search(r"/APCP_surface/\d+\.\d+\.\d+$", name))),
    }


def _pick_d_second(namespace):
    folder = namespace["folder"]
    log = folder / "_stand_ins" / "requests.jsonl"
    requests = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if log.is_file()
        else []
    )
    addresses = [str(r["address"]) for r in requests if r.get("program") == "aws" and r.get("address") is not None]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "aorc"
    files = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file()) if raw.is_dir() else []
    # Compared: the stores asked and the rainfall parts. The script also takes the rest of the year.
    return {
        "addresses": np.str_("\n".join(dict.fromkeys(addresses))),
        "files": np.str_("\n".join(name for name in files if re.search(r"/APCP_surface/\d+\.\d+\.\d+$", name))),
    }


_decl_d_first = lift(
    _D_KEY,
    supporting=(_UTILS,),
    cases={"year_2024": Case(values=_d_first_values, build=_d_build)},
)(_prepare_d_task)
_decl_d_second = lift(
    _D_KEY,
    supporting=(_UTILS,),
    cases={"year_2025": Case(values=_d_second_values, build=_d_build)},
)(_prepare_d_task)
_D_OUTPUTS = ("addresses", "files")


def _d_expected(year: int):
    uri = f"s3://noaa-nws-aorc-v1-1-1km/{year}.zarr/"
    return {
        "addresses": np.str_(uri),
        "files": np.str_(
            "\n".join(f"data/{year}.zarr/APCP_surface/{time}.{row}.0" for time in (0, 1) for row in (0, 1))
        ),
    }


test_d_download_first = _script_test(
    _pick_d_first,
    evidence=_evidence(_D, 1, 65, "AORC yearly zarr S3 sync", "mixed"),
    declaration=_decl_d_first,
    new=red_on_arrival.new_side(_D_KEY),
    case="year_2024",
    licences=dict.fromkeys(_D_OUTPUTS, Exact()),
    hand_worked=_d_expected(2024),
)
test_d_download_second = _script_test(
    _pick_d_second,
    evidence=_evidence(_D, 1, 65, "AORC yearly zarr S3 sync", "mixed"),
    declaration=_decl_d_second,
    new=red_on_arrival.new_side(_D_KEY),
    case="year_2025",
    licences=dict.fromkeys(_D_OUTPUTS, Exact()),
    hand_worked=_d_expected(2025),
)


# ---------------------------------------------------------------------------
# A damaged file is fetched again (_da_cmbn lines 257-284)

_CMBN = f"{_LEGACY}/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"
_CMBN_KEY = f"{_CMBN}:182-410"


def _redownload_values():
    return {"in_date": "20200101"}


def _redownload_build(values, folder):
    damaged = folder / "MRMS_PrecipRate_20200101-000000.grib2"
    damaged.write_bytes(b"cut")
    frame = xr.Dataset(
        {"unknown": (("time", "latitude", "longitude"), np.zeros((1, 2, 2)))},
        coords={
            "time": [np.datetime64("2020-01-01T00:00:00", "ns")],
            "latitude": np.array([35.0, 36.0]),
            "longitude": np.array([-80.0, -79.0]),
        },
    )
    packed = gzip.compress(b"GRIB a whole file of two minutes\n", mtime=0)

    def retrieve(address, target):
        with open(folder / "asked.txt", "a", encoding="utf-8") as log:
            log.write(address + "\n")
        Path(target).write_bytes(packed)
        return target, None

    return {
        "files": [str(damaged)],
        "in_date": str(values["in_date"]),
        "damaged": damaged,
        "packed": packed,
        "dataset": frame,
        "retrieve": retrieve,
    }


@lift(
    _CMBN_KEY,
    supporting=(f"{_CMBN}:169-181",),
    cases={"damaged_file": Case(values=_redownload_values, build=_redownload_build)},
    adapted=True,
    lines=((257, 284),),
)
def _redownload_prepare(loaded):
    import cfgrib

    def open_file(path, **kwargs):
        # Only the damaged bytes: the legacy text opens the new file before it has closed it.
        if Path(path).read_bytes() == b"cut":
            raise EOFError(path)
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
        "v_lats_most_recent": loaded["dataset"].latitude,
        "v_lons_most_recent": loaded["dataset"].longitude,
    }
    return names, {
        "xarray.open_dataset": lambda path, **kwargs: loaded["dataset"],
        "cfgrib.open_file": open_file,
        "urllib.request.urlretrieve": loaded["retrieve"],
    }


def _pick_redownload(namespace):
    [path] = namespace["files"]
    asked = (Path(path).parent / "asked.txt").read_text(encoding="utf-8").splitlines()
    return {
        "address": np.str_("\n".join(asked)),
        "content": np.str_(Path(path).read_bytes().decode()),
    }


test_redownload_damaged_file = equivalence(
    evidence=_evidence(_CMBN, 182, 410, "fetch a damaged GRIB file again", "mixed"),
    declaration=_redownload_prepare,
    new=red_on_arrival.new_side(_CMBN_KEY, lines=((257, 284),)),
    case="damaged_file",
    licences=dict.fromkeys(("address", "content"), Exact()),
    hand_worked={
        "address": np.str_(
            "https://mtarchive.geol.iastate.edu/2020/01/01/mrms/ncep/PrecipRate/MRMS_PrecipRate_20200101-000000.grib2.gz"
        ),
        "content": np.str_("GRIB a whole file of two minutes\n"),
    },
)(_pick_redownload)


# ---------------------------------------------------------------------------
# The cut of a grid to a rectangle (__utils lines 101-103, _da2_resampling_to_same_tstep lines 212-213)


def _prepare_cut(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


_decl_cut_other = lift(
    _q.CLIP_OTHER,
    lines=((101, 103),),
    cases={
        "default_cut": Case(values=_q._clip_other_values, build=_q._build_clip_other),
        "uneven_cut": Case(values=_q._clip_other_uneven_values, build=_q._build_clip_other),
    },
)(_prepare_cut)
_decl_cut_domain = lift(
    _q.CLIP_DOMAIN,
    lines=((212, 213),),
    cases={
        "default_cut": Case(values=_q._clip_domain_values, build=_q._build_clip_domain),
        "uneven_cut": Case(values=_q._clip_domain_uneven_values, build=_q._build_clip_domain),
        "two_shapes_cut": Case(values=_q._clip_domain_two_shapes_values, build=_q._build_clip_domain),
        "east_longitudes_cut": Case(values=_q._clip_domain_east_longitudes_values, build=_q._build_clip_domain),
    },
)(_prepare_cut)


def _pick_cut_other(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    return {"clipped": namespace["clip_ds_to_another_ds"](loaded["clip"], loaded["target"]).rainrate}


def _pick_cut_domain(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    return {"clipped": namespace["clip_ds_to_transposition_domain"](loaded["ds"], loaded["gdf"]).rainrate}


def _cut_test(declaration, picker, path, first, last, lines, case, **checks):
    item = f"{path}:{first}-{last}"
    return equivalence(
        evidence=_evidence(path, first, last, "clip a grid to a rectangle", "resampling"),
        declaration=declaration,
        new=red_on_arrival.new_side(item, lines=lines),
        case=case,
        licences={"clipped": Exact()},
        **checks,
    )(picker)


def _hand_cut_two_shapes(outputs):
    return _q._check_clipped(
        outputs["clipped"], [29.0, 30.0, 31.0], [280.0, 281.0], [[7.0, 8.0], [12.0, 13.0], [17.0, 18.0]]
    )


def _hand_cut_east_longitudes(outputs):
    return getattr(outputs["clipped"], "shape", None) == (0, 0)


test_cut_to_another_dataset = _cut_test(
    _decl_cut_other, _pick_cut_other, _q.UTILS, 94, 104, ((101, 103),), "default_cut"
)
test_cut_to_another_dataset_uneven = _cut_test(
    _decl_cut_other, _pick_cut_other, _q.UTILS, 94, 104, ((101, 103),), "uneven_cut"
)
test_cut_to_transposition_domain = _cut_test(
    _decl_cut_domain, _pick_cut_domain, _q.DA2, 208, 214, ((212, 213),), "default_cut"
)
test_cut_to_transposition_domain_uneven = _cut_test(
    _decl_cut_domain, _pick_cut_domain, _q.DA2, 208, 214, ((212, 213),), "uneven_cut"
)
test_cut_to_transposition_domain_two_shapes = _cut_test(
    _decl_cut_domain,
    _pick_cut_domain,
    _q.DA2,
    208,
    214,
    ((212, 213),),
    "two_shapes_cut",
    hand_worked=_hand_cut_two_shapes,
    right=_q._right_domain_two_shapes,
)
test_cut_to_transposition_domain_east_longitudes = _cut_test(
    _decl_cut_domain,
    _pick_cut_domain,
    _q.DA2,
    208,
    214,
    ((212, 213),),
    "east_longitudes_cut",
    hand_worked=_hand_cut_east_longitudes,
    right=_q._right_domain_east_longitudes,
)


EXPECTED = [
    reference_values.Expected(declaration=_decl, picker=_picker, case=case, side=side, runner=runner)
    for _decl, _picker, case, runner in (
        (_decl_a2_constants, _pick_a2_constants, "default", None),
        (_decl_a2_load_negative, _pick_a2_load_negative, "negative", None),
        (_decl_a2_load_positive, _pick_a2_load_positive, "positive", None),
        (_decl_a2_call_two, _pick_a2_call_two_years, "two_years", None),
        (_decl_a2_call_three, _pick_a2_call_three_years, "three_years", None),
        (_decl_wl_params_january, _pick_wl_params_january, "january", None),
        (_decl_wl_params_december, _pick_wl_params_december, "december", None),
        (_decl_wl_data_ok, _pick_wl_data_ok, "all_ok", None),
        (_decl_wl_data_fail, _pick_wl_data_fail, "all_fail", None),
        (_decl_wl_loop_two_years, _pick_wl_loop_two_years, "two_years_ok", None),
        (_decl_wl_loop_three_errors, _pick_wl_loop_three_errors, "one_year_three_errors", None),
        (_decl_wl_loop_one_error, _pick_wl_loop_one_error, "one_year_one_error", None),
        (_decl_aa_2001, _pick_aa_2001, "year_2001", lift_runner.run_script),
        (_decl_aa_2011, _pick_aa_2011, "year_2011", lift_runner.run_script),
        (_decl_ab, _pick_ab, "day_105", lift_runner.run_script),
        (_decl_c_before, _pick_c_before, "outside_window", lift_runner.run_script),
        (_decl_c_processed, _pick_c_processed, "processed_with_existing", lift_runner.run_script),
        (_decl_c_first_day, _pick_c_processed, "first_download_day", lift_runner.run_script),
        (_decl_c_today, _pick_c_before, "today_excluded", lift_runner.run_script),
        (_redownload_prepare, _pick_redownload, "damaged_file", None),
        (_decl_d_first, _pick_d_first, "year_2024", lift_runner.run_script),
        (_decl_d_second, _pick_d_second, "year_2025", lift_runner.run_script),
        (_decl_cut_other, _pick_cut_other, "default_cut", None),
        (_decl_cut_other, _pick_cut_other, "uneven_cut", None),
        (_decl_cut_domain, _pick_cut_domain, "default_cut", None),
        (_decl_cut_domain, _pick_cut_domain, "uneven_cut", None),
        (_decl_cut_domain, _pick_cut_domain, "two_shapes_cut", None),
        (_decl_cut_domain, _pick_cut_domain, "east_longitudes_cut", None),
    )
    for side in ("old", "today")
]


def test_stored_records_are_valid():
    """The stored values check is its own test and fails a corpus run when a record is bad."""
    result = reference_values.check(_ROOT, EXPECTED)
    assert isinstance(result, corpus_record.Clean), result
