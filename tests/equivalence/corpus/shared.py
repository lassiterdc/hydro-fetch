"""Equivalence tests of the five rows that span systems.

The five rows each name parts of more than one system. One item keeps one builder and one
``prepare`` here; each part has its own comparison with its own picker, case name and lines.
The stored old and today values, the rulings and the reach reasons stand beside these tests.
"""

from __future__ import annotations

import json
import struct
import time
import types
from pathlib import Path
from typing import Any

import geopandas as gp
import numpy as np
import pandas as pd
import rioxarray  # noqa: F401  (registers the .rio accessor used by the lifted text)
import xarray as xr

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
DWLD = f"{LEGACY}/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py"
UTILS = f"{LEGACY}/hpc/__utils.py"
IEXT = f"{LEGACY}/hpc/_i_extract_mrms_at_gages.py"
DCOMP = f"{LEGACY}/local/d_compare_gaga_vs_mrms_events_vs_stageIV.py"

IEXT_IMPORTS = f"{IEXT}:1-23"
ZARR_ENCODING = f"{UTILS}:70-77"
CHECK_DUPLICATES = f"{IEXT}:53-68"

DWLD_KEY = f"{DWLD}:207-273"
MRMS_LISTING = f"{IEXT}:39-52"
AT_GAGES = f"{IEXT}:69-145"
OPTIONS = f"{UTILS}:19-34"
EVENT_DEPTH = f"{DCOMP}:151-168"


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
# _a_dwnld_and_process_water-level-data.py:207-273 -- water level, surge, exports
# ---------------------------------------------------------------------------

# kept lines (normalization): deduplicate the series and convert EST to UTC
# 220-223 correction: surge_ft from water level and tide prediction
# 231-234 correction: hourly surge_ft from hourly water level and tide prediction
# 246-272 delivery: metadata, csv, shapefile and SWMM exports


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


dwld_water_level = lift(
    DWLD_KEY,
    cases={
        "default": Case(values=_dwld_default_values, build=_dwld_build),
        "duplicates": Case(values=_dwld_duplicates_values, build=_dwld_build),
    },
)(dwld_prepare)

dwld_surge = lift(
    DWLD_KEY,
    lines=((220, 223),),
    cases={
        "default_surge": Case(values=_dwld_default_values, build=_dwld_build),
        "duplicates_surge": Case(values=_dwld_duplicates_values, build=_dwld_build),
    },
)(dwld_prepare)

dwld_hourly_surge = lift(
    DWLD_KEY,
    lines=((231, 234),),
    cases={
        "default_hourly_surge": Case(values=_dwld_default_values, build=_dwld_build),
        "duplicates_hourly_surge": Case(values=_dwld_duplicates_values, build=_dwld_build),
    },
)(dwld_prepare)

dwld_export = lift(
    DWLD_KEY,
    lines=((246, 272),),
    cases={
        "default_export": Case(values=_dwld_default_values, build=_dwld_build),
        "duplicates_export": Case(values=_dwld_duplicates_values, build=_dwld_build),
    },
)(dwld_prepare)


def dwld_pick_water_level(namespace):
    surge = pd.read_csv(namespace["f_water_level_storm_surge"], parse_dates=["date_time"])
    hourly = pd.read_csv(namespace["f_water_level_storm_surge_hrly"], parse_dates=["date_time"])
    return {
        "surge_time": surge["date_time"].to_numpy().astype("datetime64[s]"),
        "surge_waterlevel": surge["waterlevel_ft"].to_numpy().astype("f8"),
        "surge_tide": surge["tide_ft"].to_numpy().astype("f8"),
        "hourly_time": hourly["date_time"].to_numpy().astype("datetime64[s]"),
        "hourly_waterlevel": hourly["waterlevel_ft_hrly"].to_numpy().astype("f8"),
        "hourly_tide": hourly["tide_ft"].to_numpy().astype("f8"),
    }


def dwld_pick_surge(namespace):
    surge = pd.read_csv(namespace["f_water_level_storm_surge"], parse_dates=["date_time"])
    return {"surge_ft": surge["surge_ft"].to_numpy().astype("f8")}


def dwld_pick_hourly_surge(namespace):
    hourly = pd.read_csv(namespace["f_water_level_storm_surge_hrly"], parse_dates=["date_time"])
    return {"hourly_surge_ft": hourly["surge_ft_hrly"].to_numpy().astype("f8")}


def dwld_pick_export(namespace):
    meta = json.loads(Path(namespace["f_out_a_meta"]).read_text(encoding="utf-8"))
    shp = Path(namespace["f_out_a_shp"]).read_bytes()
    point = struct.unpack_from("<2d", shp, 112)
    lines = Path(namespace["f_out_swmm_waterlevel"]).read_text(encoding="utf-8").splitlines()
    table = pd.read_csv(namespace["f_water_level_storm_surge"], parse_dates=["date_time"])
    hourly = pd.read_csv(namespace["f_water_level_storm_surge_hrly"], parse_dates=["date_time"])
    return {
        "csv_time": table["date_time"].to_numpy().astype("datetime64[s]"),
        "csv_waterlevel": table["waterlevel_ft"].to_numpy().astype("f8"),
        "csv_tide": table["tide_ft"].to_numpy().astype("f8"),
        "csv_hourly_time": hourly["date_time"].to_numpy().astype("datetime64[s]"),
        "csv_hourly_waterlevel": hourly["waterlevel_ft_hrly"].to_numpy().astype("f8"),
        "gage_point_coordinates": np.array([point[0], point[1]], dtype="f8"),
        "metadata_name": np.array([meta["name"]], dtype=str),
        "metadata_lat": np.array(meta["lat"], dtype="f8"),
        "metadata_lng": np.array(meta["lng"], dtype="f8"),
        "swmm_lines": np.array(lines, dtype=str),
    }


_hand_dwld_default_water_level = {
    "surge_time": lambda value: (
        list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00", "2020-01-01T05:06:00"]
    ),
    "surge_waterlevel": lambda value: list(value) == [3.0, 3.5],
    "surge_tide": lambda value: list(value) == [1.0, 1.5],
    "hourly_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00"],
    "hourly_waterlevel": lambda value: list(value) == [2.0],
    "hourly_tide": lambda value: list(value) == [1.0],
}

_hand_dwld_duplicates_water_level = {
    "surge_time": lambda value: (
        list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00", "2020-01-01T05:12:00"]
    ),
    "surge_waterlevel": lambda value: list(value) == [3.0, 5.0],
    "surge_tide": lambda value: list(value) == [1.0, 1.0],
    "hourly_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:12:00"],
    "hourly_waterlevel": lambda value: list(value) == [4.0],
    "hourly_tide": lambda value: list(value) == [1.0],
}

_hand_dwld_default_surge = {"surge_ft": lambda value: list(value) == [2.0, 2.0]}
_hand_dwld_duplicates_surge = {"surge_ft": lambda value: list(value) == [2.0, 4.0]}
_hand_dwld_default_hourly_surge = {"hourly_surge_ft": lambda value: list(value) == [1.0]}
_hand_dwld_duplicates_hourly_surge = {"hourly_surge_ft": lambda value: list(value) == [3.0]}

_hand_dwld_default_export = {
    "csv_time": lambda value: (
        list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00", "2020-01-01T05:06:00"]
    ),
    "csv_waterlevel": lambda value: list(value) == [3.0, 3.5],
    "csv_tide": lambda value: list(value) == [1.0, 1.5],
    "csv_hourly_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00"],
    "csv_hourly_waterlevel": lambda value: list(value) == [2.0],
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

_hand_dwld_duplicates_export = {
    "csv_time": lambda value: (
        list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:00:00", "2020-01-01T05:12:00"]
    ),
    "csv_waterlevel": lambda value: list(value) == [3.0, 5.0],
    "csv_tide": lambda value: list(value) == [1.0, 1.0],
    "csv_hourly_time": lambda value: list(value.astype("datetime64[s]").astype(str)) == ["2020-01-01T05:12:00"],
    "csv_hourly_waterlevel": lambda value: list(value) == [4.0],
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

_GAGE_POINT = np.array([-76.3308, 36.9467], dtype="f8")


test_dwld_water_level_default = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_water_level,
    new=red.new_side(DWLD_KEY),
    case="default",
    hand_worked=_hand_dwld_default_water_level,
)(dwld_pick_water_level)

test_dwld_water_level_duplicates = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_water_level,
    new=red.new_side(DWLD_KEY),
    case="duplicates",
    hand_worked=_hand_dwld_duplicates_water_level,
)(dwld_pick_water_level)

test_dwld_surge_default = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_surge,
    new=red.new_side(DWLD_KEY, lines=((220, 223),)),
    case="default_surge",
    hand_worked=_hand_dwld_default_surge,
)(dwld_pick_surge)

test_dwld_surge_duplicates = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_surge,
    new=red.new_side(DWLD_KEY, lines=((220, 223),)),
    case="duplicates_surge",
    hand_worked=_hand_dwld_duplicates_surge,
)(dwld_pick_surge)

test_dwld_hourly_surge_default = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_hourly_surge,
    new=red.new_side(DWLD_KEY, lines=((231, 234),)),
    case="default_hourly_surge",
    hand_worked=_hand_dwld_default_hourly_surge,
)(dwld_pick_hourly_surge)

test_dwld_hourly_surge_duplicates = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_hourly_surge,
    new=red.new_side(DWLD_KEY, lines=((231, 234),)),
    case="duplicates_hourly_surge",
    hand_worked=_hand_dwld_duplicates_hourly_surge,
)(dwld_pick_hourly_surge)

test_dwld_export_default = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_export,
    new=red.new_side(DWLD_KEY, lines=((246, 272),)),
    case="default_export",
    hand_worked=_hand_dwld_default_export,
    right={"gage_point_coordinates": _GAGE_POINT},
)(dwld_pick_export)

test_dwld_export_duplicates = equivalence(
    _evidence(DWLD, 207, 273, "build water-level dataset, csv, map and SWMM export"),
    declaration=dwld_export,
    new=red.new_side(DWLD_KEY, lines=((246, 272),)),
    case="duplicates_export",
    hand_worked=_hand_dwld_duplicates_export,
    right={"gage_point_coordinates": _GAGE_POINT},
)(dwld_pick_export)


# ---------------------------------------------------------------------------
# hpc/_i_extract_mrms_at_gages.py:39-52 -- MRMS file listing and gage bounds
# ---------------------------------------------------------------------------

# kept lines (acquisition): MRMS file listing by year or all, excluding QAQC files
# 50-51 query: bounds of the gage shapefile buffered 2500 units


def _listing_values(year):
    def values():
        return {
            "year": year,
            "files": ["2015_mrms_a.zarr", "2015_mrms_qaqc.zarr", "2016_mrms_b.zarr"],
            "points": np.array([[260.0, 30.0]], dtype="float64"),
        }

    return values


def _listing_build(values, folder):
    import geopandas as gpd
    import numpy as np
    import shapely.geometry

    mrms = folder / "mrms"
    mrms.mkdir()
    for name in values["files"]:
        (mrms / str(name)).mkdir()
    points = np.asarray(values["points"], dtype="float64")
    gdf = gpd.GeoDataFrame(
        geometry=[shapely.geometry.Point(float(point[0]), float(point[1])) for point in points],
        crs="EPSG:4326",
    )
    gages = folder / "rain_gages.geojson"
    gdf.to_file(gages, driver="GeoJSON")
    return {"fldr_mrms": str(mrms) + "/", "shp_gages": str(gages), "year": str(values["year"])}


def _gage_bounds_values(year):
    def values():
        return {
            "year": year,
            # two gages near Norfolk, longitude and latitude
            "points": np.array([[-76.33, 36.85], [-76.22, 36.93]], dtype="float64"),
        }

    return values


def _gage_bounds_build(values, folder):
    """A gage shapefile in metres (UTM 18N), the unit the legacy 2500 is a distance in."""
    import geopandas as gpd
    import numpy as np
    import shapely.geometry

    mrms = folder / "mrms"
    mrms.mkdir()
    points = np.asarray(values["points"], dtype="float64")
    gdf = gpd.GeoDataFrame(
        geometry=[shapely.geometry.Point(float(point[0]), float(point[1])) for point in points],
        crs="EPSG:4326",
    ).to_crs("EPSG:32618")
    gages = folder / "rain_gages.shp"
    gdf.to_file(gages)
    return {"fldr_mrms": str(mrms) + "/", "shp_gages": str(gages), "year": str(values["year"])}


def mrms_listing_prepare(loaded):
    return (
        {
            "year": loaded["year"],
            "fldr_mrms": loaded["fldr_mrms"],
            "shp_gages": loaded["shp_gages"],
        },
        {"__utils": types.SimpleNamespace(__all__=()), "builtins._hydro_fetch_case": loaded},
    )


mrms_listing_files = lift(
    MRMS_LISTING,
    supporting=(IEXT_IMPORTS,),
    cases={
        "year": Case(values=_listing_values("2015"), build=_listing_build),
        "all": Case(values=_listing_values("all"), build=_listing_build),
    },
)(mrms_listing_prepare)

mrms_listing_bounds = lift(
    MRMS_LISTING,
    supporting=(IEXT_IMPORTS,),
    lines=((50, 51),),
    cases={
        "metres_year_bounds": Case(values=_gage_bounds_values("2015"), build=_gage_bounds_build),
        "metres_all_bounds": Case(values=_gage_bounds_values("all"), build=_gage_bounds_build),
    },
)(mrms_listing_prepare)


def mrms_listing_pick_files(namespace):
    names = sorted(Path(str(item)).name for item in namespace["lst_f_mrms"])
    return {"files": np.asarray(names, dtype=str)}


def mrms_listing_pick_bounds(namespace):
    bounds = np.array(
        [namespace["minx"], namespace["miny"], namespace["maxx"], namespace["maxy"]],
        dtype="float64",
    )
    return {"bounds": np.round(bounds, 9)}


def _hand_listing_year(outputs):
    import numpy as np

    files = [str(item) for item in np.asarray(outputs["files"])]
    return files == ["2015_mrms_a.zarr", "2015_mrms_qaqc.zarr"]


def _right_listing_year(output, value):
    import numpy as np

    # The quality file is no product (DQ-2).
    return output == "files" and [str(item) for item in np.asarray(value)] == ["2015_mrms_a.zarr"]


def _hand_listing_all(outputs):
    import numpy as np

    files = [str(item) for item in np.asarray(outputs["files"])]
    return files == ["2015_mrms_a.zarr", "2016_mrms_b.zarr"]


def _gage_box_on_the_ground():
    """The box 2500 m north, south, east and west of the two gages, measured on the ellipsoid."""
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    reached = [
        geod.fwd(lon, lat, azimuth, 2500.0)[:2]
        for lon, lat in ((-76.33, 36.85), (-76.22, 36.93))
        for azimuth in (0.0, 90.0, 180.0, 270.0)
    ]
    longitudes, latitudes = zip(*reached, strict=True)
    return [min(longitudes), min(latitudes), max(longitudes), max(latitudes)]


def _near_gage_box(value):
    import numpy as np

    # 1e-5 degrees is about 1 m; the metres of the UTM grid are shorter than ground metres by less than that
    return bool(np.allclose(np.asarray(value, dtype="float64"), _gage_box_on_the_ground(), rtol=0.0, atol=1e-5))


def _hand_listing_bounds(outputs):
    return _near_gage_box(outputs["bounds"])


def _right_listing_bounds(output, value):
    return output == "bounds" and _near_gage_box(value)


test_listing_year = equivalence(
    _evidence(IEXT, 39, 52, "MRMS file listing and gage neighborhood bounds", "elementwise"),
    declaration=mrms_listing_files,
    new=red.new_side(MRMS_LISTING),
    case="year",
    hand_worked=_hand_listing_year,
    right=_right_listing_year,
)(mrms_listing_pick_files)

test_listing_all = equivalence(
    _evidence(IEXT, 39, 52, "MRMS file listing and gage neighborhood bounds", "elementwise"),
    declaration=mrms_listing_files,
    new=red.new_side(MRMS_LISTING),
    case="all",
    hand_worked=_hand_listing_all,
)(mrms_listing_pick_files)

test_listing_year_bounds = equivalence(
    _evidence(IEXT, 39, 52, "MRMS file listing and gage neighborhood bounds", "elementwise"),
    declaration=mrms_listing_bounds,
    new=red.new_side(MRMS_LISTING, lines=((50, 51),)),
    case="metres_year_bounds",
    hand_worked=_hand_listing_bounds,
    right=_right_listing_bounds,
)(mrms_listing_pick_bounds)

test_listing_all_bounds = equivalence(
    _evidence(IEXT, 39, 52, "MRMS file listing and gage neighborhood bounds", "elementwise"),
    declaration=mrms_listing_bounds,
    new=red.new_side(MRMS_LISTING, lines=((50, 51),)),
    case="metres_all_bounds",
    hand_worked=_hand_listing_bounds,
    right=_right_listing_bounds,
)(mrms_listing_pick_bounds)


# ---------------------------------------------------------------------------
# hpc/_i_extract_mrms_at_gages.py:69-145 -- MRMS extraction at gages
# ---------------------------------------------------------------------------

# kept lines (normalization): duplicate check, reference coordinates and coordinate repair
# 98-99 acquisition: cut each dataset to the buffered gage box
# 101-117 and 138-142 fitness: fill missing QAQC variables, split rain/QAQC and store QAQC
# 120-136 product: concatenate and store the rain variables


def _at_gages_values():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00"],
        "latitude": np.array([29.9, 30.0, 30.2], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "a_rain": np.array(
            [[[1.0, 11.0], [2.0, 12.0], [3.0, 13.0]], [[4.0, 14.0], [5.0, 15.0], [6.0, 16.0]]],
            dtype="float64",
        ),
        "a_flag": np.array([[7.0, 17.0], [8.0, 18.0], [9.0, 19.0]], dtype="float64"),
        "b_rain": np.array(
            [[[10.0, 20.0], [11.0, 21.0], [12.0, 22.0]], [[13.0, 23.0], [14.0, 24.0], [15.0, 25.0]]],
            dtype="float64",
        ),
        "c_rain": np.array(
            [[[20.0, 30.0], [21.0, 31.0], [22.0, 32.0]], [[23.0, 33.0], [24.0, 34.0], [25.0, 35.0]]],
            dtype="float64",
        ),
        "c_latitude": np.array([29.9, 29.9, 30.2], dtype="float64"),
        "bounds": np.array([-100.25, 29.0, -98.5, 31.0], dtype="float64"),
        "year": "2015",
    }


def _at_gages_outside_values():
    shape = (2, 4, 3)
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00"],
        "latitude": np.array([28.0, 29.9, 30.0, 30.2], dtype="float64"),
        "longitude": np.array([260.0, 261.0, 262.0], dtype="float64"),
        "a_rain": np.arange(24.0, dtype="float64").reshape(shape) + 1.0,
        "a_flag": np.arange(12.0, dtype="float64").reshape(4, 3) + 7.0,
        "b_rain": np.arange(24.0, dtype="float64").reshape(shape) + 10.0,
        "c_rain": np.arange(24.0, dtype="float64").reshape(shape) + 20.0,
        "c_latitude": np.array([28.0, 29.9, 29.9, 30.2], dtype="float64"),
        "bounds": np.array([-100.25, 29.0, -98.5, 31.0], dtype="float64"),
        "year": "2015",
    }


def _at_gages_cut_values():
    """The default case on an even grid: the cut refuses rows that are no grid."""
    latitude = np.array([29.8, 30.0, 30.2], dtype="float64")
    return {**_at_gages_values(), "latitude": latitude, "c_latitude": latitude}


def _at_gages_cut_outside_values():
    """Rows and a column outside the box, on an even grid."""
    latitude = np.array([28.5, 29.5, 30.5, 31.5], dtype="float64")
    return {**_at_gages_outside_values(), "latitude": latitude, "c_latitude": latitude}


def _at_gages_days_values():
    """One file for each day and one grid, as the store lines receive them after the repair."""
    values = _at_gages_values()
    return {**values, "c_latitude": values["latitude"], "days": [0, 1, 2]}


def _at_gages_build(values, folder):
    import numpy as np
    import pandas as pd
    import xarray as xr

    times = pd.to_datetime(list(values["times"]))
    latitude = np.asarray(values["latitude"], dtype="float64")
    longitude = np.asarray(values["longitude"], dtype="float64")
    mrms = folder / "mrms"
    mrms.mkdir()
    paths = []
    specs = [
        ("2015_mrms_a.zarr", True, np.asarray(values["a_rain"], dtype="float64"), np.asarray(values["a_flag"])),
        ("2015_mrms_b.zarr", False, np.asarray(values["b_rain"], dtype="float64"), None),
        ("2015_mrms_c.zarr", False, np.asarray(values["c_rain"], dtype="float64"), None),
    ]
    for day, (name, flagged, rain, flag) in zip(values.get("days", [0, 0, 0]), specs, strict=True):
        lat = np.asarray(values["c_latitude"], dtype="float64") if name == "2015_mrms_c.zarr" else latitude
        coords: dict[str, Any] = {
            "bias_corrected": np.array([flagged], dtype=bool),
            "time": times + pd.Timedelta(days=day),
            "latitude": lat,
            "longitude": longitude,
        }
        data_vars: dict[str, Any] = {
            "rainrate": (("bias_corrected", "time", "latitude", "longitude"), rain[None, ...]),
        }
        if flag is not None:
            data_vars["qaqc_flag"] = (("bias_corrected", "latitude", "longitude"), flag[None, ...])
        dataset = xr.Dataset(data_vars, coords=coords)
        path = mrms / name
        dataset.to_zarr(str(path), mode="w")
        paths.append(str(path))
    out = folder / "out"
    out.mkdir()
    bounds = np.asarray(values["bounds"], dtype="float64")
    return {
        "lst_f_mrms": paths,
        "minx": float(bounds[0]),
        "miny": float(bounds[1]),
        "maxx": float(bounds[2]),
        "maxy": float(bounds[3]),
        "year": str(values["year"]),
        "fldr_out_zarr": str(out) + "/",
    }


def at_gages_prepare(loaded):
    import dask

    return (
        {
            "xr": xr,
            "pd": pd,
            "dask": dask,
            "time": time,
            "engine": "zarr",
            "year": loaded["year"],
            "fldr_out_zarr": loaded["fldr_out_zarr"],
            "start_time": 0.0,
            "bm_time0": 0.0,
            "lst_f_mrms": loaded["lst_f_mrms"],
            "minx": loaded["minx"],
            "miny": loaded["miny"],
            "maxx": loaded["maxx"],
            "maxy": loaded["maxy"],
        },
        {"builtins._hydro_fetch_case": loaded},
    )


at_gages_reference = lift(
    AT_GAGES,
    supporting=(ZARR_ENCODING, CHECK_DUPLICATES),
    adapted=True,
    cases={"default": Case(values=_at_gages_values, build=_at_gages_build)},
)(at_gages_prepare)

at_gages_cut = lift(
    AT_GAGES,
    supporting=(ZARR_ENCODING, CHECK_DUPLICATES),
    lines=((98, 99),),
    adapted=True,
    cases={
        "default_cut": Case(values=_at_gages_cut_values, build=_at_gages_build),
        "outside_cut": Case(values=_at_gages_cut_outside_values, build=_at_gages_build),
    },
)(at_gages_prepare)

at_gages_statistics = lift(
    AT_GAGES,
    supporting=(ZARR_ENCODING, CHECK_DUPLICATES),
    lines=((101, 117), (138, 142)),
    adapted=True,
    cases={"default_statistics": Case(values=_at_gages_values, build=_at_gages_build)},
)(at_gages_prepare)

at_gages_store = lift(
    AT_GAGES,
    supporting=(ZARR_ENCODING, CHECK_DUPLICATES),
    lines=((120, 136),),
    adapted=True,
    cases={"days_store": Case(values=_at_gages_days_values, build=_at_gages_build)},
)(at_gages_prepare)


def at_gages_pick_reference(namespace):
    return {
        "rain_latitude": np.asarray(namespace["latitudes"].values, dtype="float64"),
        "rain_longitude": np.asarray(namespace["longitudes"].values, dtype="float64"),
    }


def at_gages_pick_cut(namespace):
    base = namespace["fldr_out_zarr"]
    year = namespace["year"]
    rain = xr.open_dataset(f"{base}{year}_mrms_at_gages.zarr", engine="zarr", consolidated=True).load()
    return {
        "cut_latitude": np.asarray(rain["latitude"].values, dtype="float64"),
        "cut_longitude": np.asarray(rain["longitude"].values, dtype="float64"),
    }


def at_gages_pick_statistics(namespace):
    base = namespace["fldr_out_zarr"]
    year = namespace["year"]
    qaqc = xr.open_dataset(f"{base}{year}_mrms_at_gages_qaqc.zarr", engine="zarr", consolidated=True).load()

    def stamps(values):
        return np.asarray([np.datetime_as_string(item, unit="s") for item in np.asarray(values)], dtype=str)

    return {
        "qaqc_dates": stamps(qaqc["date"].values),
        "qaqc_latitude": np.asarray(qaqc["latitude"].values, dtype="float64"),
        "qaqc_longitude": np.asarray(qaqc["longitude"].values, dtype="float64"),
        "qaqc_flag": np.asarray(qaqc["qaqc_flag"].values, dtype="float64"),
    }


def at_gages_pick_store(namespace):
    base = namespace["fldr_out_zarr"]
    year = namespace["year"]
    rain = xr.open_dataset(f"{base}{year}_mrms_at_gages.zarr", engine="zarr", consolidated=True).load()

    def stamps(values):
        return np.asarray([np.datetime_as_string(item, unit="s") for item in np.asarray(values)], dtype=str)

    return {
        "rain_times": stamps(rain["time"].values),
        "rain_bias_corrected": np.asarray(rain["bias_corrected"].values, dtype=bool),
        "rainrate": np.asarray(rain["rainrate"].values, dtype="float64"),
    }


def _hand_at_gages_reference(outputs):
    return bool(
        np.allclose(np.asarray(outputs["rain_latitude"], dtype="float64"), np.array([29.9, 30.0, 30.2]))
        and np.allclose(np.asarray(outputs["rain_longitude"], dtype="float64"), np.array([260.0, 261.0]))
    )


def _cut_to(outputs, latitude):
    return bool(
        np.array_equal(np.asarray(outputs["cut_latitude"], dtype="float64"), np.array(latitude))
        and np.array_equal(np.asarray(outputs["cut_longitude"], dtype="float64"), np.array([260.0, 261.0]))
    )


def _hand_at_gages_cut(outputs):
    return _cut_to(outputs, [29.8, 30.0, 30.2])


def _hand_at_gages_cut_outside(outputs):
    return _cut_to(outputs, [29.5, 30.5])


def _hand_at_gages_statistics(outputs):
    flags = np.asarray(outputs["qaqc_flag"], dtype="float64")
    expected_flag = np.full((3, 2, 3, 2), np.nan, dtype="float64")
    expected_flag[0, 1] = np.array([[7.0, 17.0], [8.0, 18.0], [9.0, 19.0]], dtype="float64")
    dates = [str(item) for item in np.asarray(outputs["qaqc_dates"])]
    return bool(
        flags.shape == expected_flag.shape
        and np.allclose(flags, expected_flag, equal_nan=True)
        and dates == ["2015-01-01T00:00:00"] * 3
        and np.allclose(np.asarray(outputs["qaqc_latitude"], dtype="float64"), np.array([29.9, 30.0, 30.2]))
        and np.allclose(np.asarray(outputs["qaqc_longitude"], dtype="float64"), np.array([260.0, 261.0]))
    )


def _hand_at_gages_store(outputs):
    rain = np.asarray(outputs["rainrate"], dtype="float64")
    expected_rain = np.full((2, 6, 3, 2), np.nan, dtype="float64")
    expected_rain[0, 2:4] = np.array(
        [[[10.0, 20.0], [11.0, 21.0], [12.0, 22.0]], [[13.0, 23.0], [14.0, 24.0], [15.0, 25.0]]],
        dtype="float64",
    )
    expected_rain[0, 4:6] = np.array(
        [[[20.0, 30.0], [21.0, 31.0], [22.0, 32.0]], [[23.0, 33.0], [24.0, 34.0], [25.0, 35.0]]],
        dtype="float64",
    )
    expected_rain[1, 0:2] = np.array(
        [[[1.0, 11.0], [2.0, 12.0], [3.0, 13.0]], [[4.0, 14.0], [5.0, 15.0], [6.0, 16.0]]],
        dtype="float64",
    )
    flags = np.asarray(outputs["rain_bias_corrected"], dtype=bool)
    times = [str(item) for item in np.asarray(outputs["rain_times"])]
    expected_times = [f"2015-01-0{day}T00:0{minute}:00" for day in (1, 2, 3) for minute in (0, 5)]
    return bool(
        rain.shape == expected_rain.shape
        and np.allclose(rain, expected_rain, equal_nan=True)
        and flags.tolist() == [False, True]
        and times == expected_times
    )


test_at_gages_reference = equivalence(
    _evidence(IEXT, 69, 145, "MRMS at-gage extraction and compression", "reduction"),
    declaration=at_gages_reference,
    new=red.new_side(AT_GAGES),
    case="default",
    hand_worked=_hand_at_gages_reference,
)(at_gages_pick_reference)

test_at_gages_cut_default = equivalence(
    _evidence(IEXT, 69, 145, "MRMS at-gage extraction and compression", "reduction"),
    declaration=at_gages_cut,
    new=red.new_side(AT_GAGES, lines=((98, 99),)),
    case="default_cut",
    hand_worked=_hand_at_gages_cut,
)(at_gages_pick_cut)

test_at_gages_cut_outside = equivalence(
    _evidence(IEXT, 69, 145, "MRMS at-gage extraction and compression", "reduction"),
    declaration=at_gages_cut,
    new=red.new_side(AT_GAGES, lines=((98, 99),)),
    case="outside_cut",
    hand_worked=_hand_at_gages_cut_outside,
)(at_gages_pick_cut)

test_at_gages_statistics = equivalence(
    _evidence(IEXT, 69, 145, "MRMS at-gage extraction and compression", "reduction"),
    declaration=at_gages_statistics,
    new=red.new_side(AT_GAGES, lines=((101, 117), (138, 142))),
    case="default_statistics",
    hand_worked=_hand_at_gages_statistics,
)(at_gages_pick_statistics)

test_at_gages_store = equivalence(
    _evidence(IEXT, 69, 145, "MRMS at-gage extraction and compression", "reduction"),
    declaration=at_gages_store,
    new=red.new_side(AT_GAGES, lines=((120, 136),)),
    case="days_store",
    hand_worked=_hand_at_gages_store,
)(at_gages_pick_store)


# ---------------------------------------------------------------------------
# hpc/__utils.py:19-34 -- project options
# ---------------------------------------------------------------------------

# kept lines (fitness): quantized-data-off choice and 2013-2014 exclusion from the mean
# 26-27 query: gage id attribute name in the shapefile


def _options_values():
    return {}


def _options_build(values, folder):
    return {}


def options_prepare(loaded):
    return {}


options_fitness = lift(
    OPTIONS,
    cases={"default": Case(values=_options_values, build=_options_build)},
)(options_prepare)

options_gage_names = lift(
    OPTIONS,
    lines=((26, 27),),
    cases={"default_gage_names": Case(values=_options_values, build=_options_build)},
)(options_prepare)


def options_pick_fitness(namespace):
    return {
        "use_quantized_data": np.bool_(namespace["use_quantized_data"]),
        "exclude_recent_from_mean": np.bool_(namespace["exclude_2013to2014_from_mean_for_anamolies_plot"]),
    }


def options_pick_gage_names(namespace):
    return {"gage_id_attribute_in_shapefile": np.str_(namespace["gage_id_attribute_in_shapefile"])}


def _hand_options_fitness(outputs):
    return not bool(outputs["use_quantized_data"]) and bool(outputs["exclude_recent_from_mean"])


def _hand_options_gage_names(outputs):
    return str(outputs["gage_id_attribute_in_shapefile"]) == "MONITORING"


test_options = equivalence(
    _evidence(UTILS, 19, 34, "project options from project configuration", "elementwise"),
    declaration=options_fitness,
    new=red.new_side(OPTIONS),
    case="default",
    hand_worked=_hand_options_fitness,
)(options_pick_fitness)

test_options_gage_names = equivalence(
    _evidence(UTILS, 19, 34, "project options from project configuration", "elementwise"),
    declaration=options_gage_names,
    new=red.new_side(OPTIONS, lines=((26, 27),)),
    case="default_gage_names",
    hand_worked=_hand_options_gage_names,
)(options_pick_gage_names)


# ---------------------------------------------------------------------------
# local/d_compare_gaga_vs_mrms_events_vs_stageIV.py:151-168 -- event depth factor
# ---------------------------------------------------------------------------

# the factor to inches is 1, so the converted values are sums in mm


def _depth_values_hourly():
    return {
        "times": [
            "2015-01-01T00:00:00",
            "2015-01-01T01:00:00",
            "2015-01-01T02:00:00",
            "2015-01-01T03:00:00",
        ],
        "rate": np.array([1.0, 2.0, 3.0, 4.0], dtype="float64"),
    }


def _depth_values_quarter_hourly():
    return {
        "times": [
            "2015-01-01T00:00:00",
            "2015-01-01T00:15:00",
            "2015-01-01T00:30:00",
            "2015-01-01T00:45:00",
        ],
        "rate": np.array([1.0, 2.0, 3.0, 4.0], dtype="float64"),
    }


def _depth_build(values, folder):
    import numpy as np
    import pandas as pd
    import xarray as xr

    times = pd.to_datetime(list(values["times"]))
    rate = np.asarray(values["rate"], dtype="float64")
    data = xr.DataArray(
        rate,
        dims=("time",),
        coords={"time": times},
        name="rainrate",
    )
    return {"da": data}


def depth_prepare(loaded):
    return (
        {"pd": pd, "np": np, "inches_per_mm": 1.0},
        {"builtins._hydro_fetch_case": loaded},
    )


event_depth = lift(
    EVENT_DEPTH,
    adapted=True,
    cases={
        "hourly": Case(values=_depth_values_hourly, build=_depth_build),
        "quarter_hourly": Case(values=_depth_values_quarter_hourly, build=_depth_build),
    },
)(depth_prepare)


def depth_pick(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["convert_mm_per_hour_to_in_per_event"](loaded["da"])
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in result["time"].values]
    return {
        "times": np.asarray(times, dtype=str),
        "event_sum_mm": np.asarray(result.values, dtype="float64"),
    }


def _hand_depth_hourly(outputs):
    import numpy as np

    got = np.asarray(outputs["event_sum_mm"], dtype="float64")
    times = [str(item) for item in np.asarray(outputs["times"])]
    expected = np.array([1.0, 2.0, 3.0, 4.0], dtype="float64") * 4.0
    return bool(
        got.shape == expected.shape
        and np.allclose(got, expected)
        and times
        == [
            "2015-01-01T00:00:00",
            "2015-01-01T01:00:00",
            "2015-01-01T02:00:00",
            "2015-01-01T03:00:00",
        ]
    )


def _hand_depth_quarter_hourly(outputs):
    import numpy as np

    got = np.asarray(outputs["event_sum_mm"], dtype="float64")
    times = [str(item) for item in np.asarray(outputs["times"])]
    expected = np.array([1.0, 2.0, 3.0, 4.0], dtype="float64") * 1.0
    return bool(
        got.shape == expected.shape
        and np.allclose(got, expected)
        and times
        == [
            "2015-01-01T00:00:00",
            "2015-01-01T00:15:00",
            "2015-01-01T00:30:00",
            "2015-01-01T00:45:00",
        ]
    )


test_depth_hourly = equivalence(
    _evidence(DCOMP, 151, 168, "event depth factor", "elementwise"),
    declaration=event_depth,
    new=red.new_side(EVENT_DEPTH),
    case="hourly",
    hand_worked=_hand_depth_hourly,
)(depth_pick)

test_depth_quarter_hourly = equivalence(
    _evidence(DCOMP, 151, 168, "event depth factor", "elementwise"),
    declaration=event_depth,
    new=red.new_side(EVENT_DEPTH),
    case="quarter_hourly",
    hand_worked=_hand_depth_quarter_hourly,
)(depth_pick)


# ---------------------------------------------------------------------------
# Stored reference values: every declared case, old and today
# ---------------------------------------------------------------------------

EXPECTED = [
    rv.Expected(declaration, picker, case, side)
    for declaration, picker, cases in (
        (dwld_water_level, dwld_pick_water_level, ("default", "duplicates")),
        (dwld_surge, dwld_pick_surge, ("default_surge", "duplicates_surge")),
        (dwld_hourly_surge, dwld_pick_hourly_surge, ("default_hourly_surge", "duplicates_hourly_surge")),
        (dwld_export, dwld_pick_export, ("default_export", "duplicates_export")),
        (mrms_listing_files, mrms_listing_pick_files, ("year", "all")),
        (mrms_listing_bounds, mrms_listing_pick_bounds, ("metres_year_bounds", "metres_all_bounds")),
        (at_gages_reference, at_gages_pick_reference, ("default",)),
        (at_gages_cut, at_gages_pick_cut, ("default_cut", "outside_cut")),
        (at_gages_statistics, at_gages_pick_statistics, ("default_statistics",)),
        (at_gages_store, at_gages_pick_store, ("days_store",)),
        (options_fitness, options_pick_fitness, ("default",)),
        (options_gage_names, options_pick_gage_names, ("default_gage_names",)),
        (event_depth, depth_pick, ("hourly", "quarter_hourly")),
    )
    for case in cases
    for side in ("old", "today")
]


def test_stored_values_are_valid():
    result = rv.check(ROOT, EXPECTED)
    assert isinstance(result, Clean), result
