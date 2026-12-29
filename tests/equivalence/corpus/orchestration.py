"""Equivalence tests of the three orchestration rows.

The two rows that skip work or reprocess an existing output supply a stand-in ``sys.exit`` so the
early-exit path can be observed without ending the lifted run, and every path is built in a fresh
temporary folder per side.
"""

from __future__ import annotations

import io
import os
import shutil
import types
from glob import glob
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.equivalence import corpus_record, red_on_arrival, reference_values
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.licence import Exact
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from tests.equivalence.stand_ins import network_refused  # noqa: F401

_ROOT = Path(__file__).resolve().parents[3]
_LEGACY = "_old_code_to_refactor"
_DA2 = f"{_LEGACY}/hpc/_da2_resampling_to_same_tstep.py"
_CMBN = f"{_LEGACY}/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"
_DA2_SKIP = f"{_DA2}:115-139"
_DA2_CHECK = f"{_DA2}:140-155"
_DA2_REUSE = f"{_DA2}:156-207"
_CMBN_SKIP = f"{_CMBN}:100-133"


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


# ---------------------------------------------------------------------------
# _da2_resampling_to_same_tstep.py lines 115-139: skip a missing input and clear stale scratch


def _da2_skip_present_values():
    return {
        "in_date": "20240115",
        "input_present": True,
        "stale": ["20230115", "20230115_ckpt"],
        "unrelated": ["20220115", "20220120", "20230120"],
    }


def _da2_skip_missing_values():
    return {
        "in_date": "20240115",
        "input_present": False,
        "stale": ["20230115"],
        "unrelated": [],
    }


def _da2_skip_build(values, folder):
    in_date = str(values["in_date"])
    roots = {}
    for part in ("in_folder", "out_folder", "csv_folder", "scratch_folder"):
        path = folder / part
        path.mkdir(parents=True, exist_ok=True)
        roots[part] = str(path) + "/"
    for name in values["stale"]:
        (folder / "scratch_folder" / str(name)).mkdir()
    for name in values["unrelated"]:
        (folder / "scratch_folder" / str(name)).mkdir()
    if values["input_present"]:
        (folder / "in_folder" / f"{in_date}.zarr").mkdir()
    return {
        "in_date": in_date,
        "fldr_zarr_fullres_daily": roots["in_folder"],
        "fldr_zarr_fullres_daily_constant_tstep": roots["out_folder"],
        "fldr_scratch_csv": roots["csv_folder"],
        "fldr_scratch_zarr": roots["scratch_folder"],
    }


def _da2_skip_prepare(loaded):
    calls = []

    def exit(code=None):
        calls.append(code)

    return {
        "fldr_zarr_fullres_daily": loaded["fldr_zarr_fullres_daily"],
        "fldr_zarr_fullres_daily_constant_tstep": loaded["fldr_zarr_fullres_daily_constant_tstep"],
        "fldr_scratch_csv": loaded["fldr_scratch_csv"],
        "fldr_scratch_zarr": loaded["fldr_scratch_zarr"],
        "in_date": loaded["in_date"],
        "glob": glob,
        "shutil": shutil,
        "Path": Path,
        "sys": types.SimpleNamespace(exit=exit, calls=calls),
    }, {}


def _pick_da2_skip_present(namespace):
    matched = sorted(Path(item).name for item in namespace["lst_prev_scratch_files"])
    remaining = sorted(Path(item).name for item in Path(namespace["fldr_scratch_zarr"]).iterdir())
    return {
        "prev_yr": namespace["prev_yr"],
        "out_zarr_name": np.str_(Path(namespace["fl_out_zarr"]).name),
        "out_csv_name": np.str_(Path(namespace["fl_out_csv"]).name),
        "out_csv_qaqc_name": np.str_(Path(namespace["fl_out_csv_qaqc"]).name),
        "matched": np.str_("\n".join(matched)),
        "remaining": np.str_("\n".join(remaining)),
        "input_exists": bool(Path(namespace["fl_in_zarr"]).exists()),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
    }


def _pick_da2_skip_missing(namespace):
    matched = sorted(Path(item).name for item in namespace["lst_prev_scratch_files"])
    remaining = sorted(Path(item).name for item in Path(namespace["fldr_scratch_zarr"]).iterdir())
    return {
        "prev_yr": namespace["prev_yr"],
        "out_zarr_name": np.str_(Path(namespace["fl_out_zarr"]).name),
        "out_csv_name": np.str_(Path(namespace["fl_out_csv"]).name),
        "out_csv_qaqc_name": np.str_(Path(namespace["fl_out_csv_qaqc"]).name),
        "matched": np.str_("\n".join(matched)),
        "remaining": np.str_("\n".join(remaining)),
        "input_exists": bool(Path(namespace["fl_in_zarr"]).exists()),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
    }


_decl_da2_skip_present = lift(
    _DA2_SKIP,
    cases={"input_present": Case(values=_da2_skip_present_values, build=_da2_skip_build)},
)(_da2_skip_prepare)
_decl_da2_skip_missing = lift(
    _DA2_SKIP,
    cases={"input_missing": Case(values=_da2_skip_missing_values, build=_da2_skip_build)},
)(_da2_skip_prepare)
_DA2_SKIP_OUTPUTS = (
    "prev_yr",
    "out_zarr_name",
    "out_csv_name",
    "out_csv_qaqc_name",
    "matched",
    "remaining",
    "input_exists",
    "exit_calls",
)


def _da2_skip_expected(*, stale: str, remaining: str, input_exists: bool, exit_calls: str):
    return {
        "prev_yr": 2023,
        "out_zarr_name": np.str_("20240115.zarr"),
        "out_csv_name": np.str_("da2_resampling_20240115.csv"),
        "out_csv_qaqc_name": np.str_("qaqc_of_daily_fullres_data_20240115.csv"),
        "matched": np.str_(stale),
        "remaining": np.str_(remaining),
        "input_exists": input_exists,
        "exit_calls": np.str_(exit_calls),
    }


test_da2_skip_present = equivalence(
    evidence=_evidence(_DA2, 115, 139, "previous-year scratch cleanup and missing-input skip", "mixed"),
    declaration=_decl_da2_skip_present,
    new=red_on_arrival.new_side(_DA2_SKIP),
    case="input_present",
    licences=dict.fromkeys(_DA2_SKIP_OUTPUTS, Exact()),
    hand_worked=_da2_skip_expected(
        stale="20230115\n20230115_ckpt",
        remaining="20220115\n20220120\n20230120",
        input_exists=True,
        exit_calls="",
    ),
)(_pick_da2_skip_present)
test_da2_skip_missing = equivalence(
    evidence=_evidence(_DA2, 115, 139, "previous-year scratch cleanup and missing-input skip", "mixed"),
    declaration=_decl_da2_skip_missing,
    new=red_on_arrival.new_side(_DA2_SKIP),
    case="input_missing",
    licences=dict.fromkeys(_DA2_SKIP_OUTPUTS, Exact()),
    hand_worked=_da2_skip_expected(
        stale="20230115",
        remaining="",
        input_exists=False,
        exit_calls="0",
    ),
)(_pick_da2_skip_missing)


# ---------------------------------------------------------------------------
# _da2_resampling_to_same_tstep.py lines 156-207: reuse or delete a prior output


def _da2_reuse_overwrite_values():
    return {
        "overwrite": True,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": True,
        "duplicate_lat": False,
        "shape": False,
        "final_type": "zarr",
    }


def _da2_reuse_ok_zarr_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "shape": False,
        "final_type": "zarr",
    }


def _da2_reuse_bad_duplicates_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": True,
        "shape": False,
        "final_type": "zarr",
    }


def _da2_reuse_nc_ok_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "shape": False,
        "final_type": "nc",
    }


def _da2_reuse_no_prior_values():
    return {
        "overwrite": False,
        "prior_zarr": False,
        "prior_csv": False,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "shape": True,
        "final_type": "zarr",
    }


def _da2_reuse_errors_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "shape": False,
        "final_type": "zarr",
        "zarr_error": "Errors",
        "zarr_problem": 1,
    }


def _da2_reuse_nc_errors_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "shape": False,
        "final_type": "nc",
        "nc_error": "Errors",
    }


def _da2_reuse_problem_flag_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "shape": False,
        "final_type": "zarr",
        "zarr_error": "No errors",
        "zarr_problem": 1,
    }


def _da2_reuse_duplicate_lon_values():
    return {
        "overwrite": False,
        "prior_zarr": True,
        "prior_csv": True,
        "prior_qaqc": False,
        "duplicate_lat": False,
        "duplicate_lon": True,
        "shape": False,
        "final_type": "zarr",
    }


def _da2_reuse_build(values, folder):
    zarr_path = folder / "out.zarr"
    csv_path = folder / "out.csv"
    qaqc_path = folder / "out_qaqc.csv"
    if values["prior_zarr"]:
        latitude = [-77.0, -77.0] if values["duplicate_lat"] else [-77.0, -76.0]
        longitude = [-78.0, -78.0, -76.0] if values.get("duplicate_lon", False) else [-78.0, -77.0, -76.0]
        dataset = xr.Dataset(
            {"rainrate": (("time", "latitude", "longitude"), np.zeros((1, 2, 3), dtype=np.float64))},
            coords={
                "time": np.array(["2024-01-01T00:00:00"], dtype="datetime64[ns]"),
                "latitude": np.array(latitude, dtype=np.float64),
                "longitude": np.array(longitude, dtype=np.float64),
            },
        )
        dataset.to_zarr(zarr_path, mode="w")
    if values["prior_csv"]:
        frame = pd.DataFrame(
            [
                {
                    "to_zarr_errors": str(values.get("zarr_error", "No errors")),
                    "problem_exporting_zarr": int(values.get("zarr_problem", 0)),
                    "to_nc_errors": str(values.get("nc_error", "No errors")),
                    "problem_exporting_nc": int(values.get("nc_problem", 0)),
                }
            ]
        )
        frame.to_csv(csv_path, index=False)
    if values["prior_qaqc"]:
        qaqc_path.write_text("qaqc\n", encoding="utf-8")
    shp = None
    if values["shape"]:
        points = gpd.GeoDataFrame(
            {"id": [1, 2]},
            geometry=gpd.points_from_xy([-77.5, -76.5], [-77.2, -76.8]),
            crs="EPSG:4326",
        )
        shp = io.BytesIO(points.to_json().encode("utf-8"))
    return {
        "fl_out_zarr": str(zarr_path),
        "fl_out_csv": str(csv_path),
        "fl_out_csv_qaqc": str(qaqc_path),
        "overwrite_existing_outputs": bool(values["overwrite"]),
        "final_output_type": str(values["final_type"]),
        "f_shp_sst_transom": shp,
    }


def _da2_reuse_prepare(loaded):
    calls = []

    def exit(code=None):
        calls.append(code)

    return {
        "fl_out_zarr": loaded["fl_out_zarr"],
        "fl_out_csv": loaded["fl_out_csv"],
        "fl_out_csv_qaqc": loaded["fl_out_csv_qaqc"],
        "overwrite_existing_outputs": loaded["overwrite_existing_outputs"],
        "final_output_type": loaded["final_output_type"],
        "f_shp_sst_transom": loaded["f_shp_sst_transom"],
        "pd": pd,
        "xr": xr,
        "gp": gpd,
        "sys": types.SimpleNamespace(exit=exit, calls=calls),
        "Path": Path,
        "shutil": shutil,
        "os": os,
    }, {}


def _pick_da2_reuse_overwrite(namespace):
    transdomain = namespace["gdf_transdomain"]
    return {
        "check": bool(namespace["check"]),
        "check2": bool(namespace["check2"]),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
        "zarr_exists": bool(Path(namespace["fl_out_zarr"]).exists()),
        "csv_exists": bool(Path(namespace["fl_out_csv"]).exists()),
        "csv_qaqc_exists": bool(Path(namespace["fl_out_csv_qaqc"]).exists()),
        "transdomain": np.str_("none" if transdomain is None else str(len(transdomain))),
    }


def _pick_da2_reuse_ok_zarr(namespace):
    transdomain = namespace["gdf_transdomain"]
    return {
        "check": bool(namespace["check"]),
        "check2": bool(namespace["check2"]),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
        "zarr_exists": bool(Path(namespace["fl_out_zarr"]).exists()),
        "csv_exists": bool(Path(namespace["fl_out_csv"]).exists()),
        "csv_qaqc_exists": bool(Path(namespace["fl_out_csv_qaqc"]).exists()),
        "transdomain": np.str_("none" if transdomain is None else str(len(transdomain))),
    }


def _pick_da2_reuse_bad_duplicates(namespace):
    transdomain = namespace["gdf_transdomain"]
    return {
        "check": bool(namespace["check"]),
        "check2": bool(namespace["check2"]),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
        "zarr_exists": bool(Path(namespace["fl_out_zarr"]).exists()),
        "csv_exists": bool(Path(namespace["fl_out_csv"]).exists()),
        "csv_qaqc_exists": bool(Path(namespace["fl_out_csv_qaqc"]).exists()),
        "transdomain": np.str_("none" if transdomain is None else str(len(transdomain))),
    }


def _pick_da2_reuse_nc_ok(namespace):
    transdomain = namespace["gdf_transdomain"]
    return {
        "check": bool(namespace["check"]),
        "check2": bool(namespace["check2"]),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
        "zarr_exists": bool(Path(namespace["fl_out_zarr"]).exists()),
        "csv_exists": bool(Path(namespace["fl_out_csv"]).exists()),
        "csv_qaqc_exists": bool(Path(namespace["fl_out_csv_qaqc"]).exists()),
        "transdomain": np.str_("none" if transdomain is None else str(len(transdomain))),
    }


def _pick_da2_reuse_no_prior(namespace):
    transdomain = namespace["gdf_transdomain"]
    return {
        "check": bool(namespace["check"]),
        "check2": bool(namespace["check2"]),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
        "zarr_exists": bool(Path(namespace["fl_out_zarr"]).exists()),
        "csv_exists": bool(Path(namespace["fl_out_csv"]).exists()),
        "csv_qaqc_exists": bool(Path(namespace["fl_out_csv_qaqc"]).exists()),
        "transdomain": np.str_("none" if transdomain is None else str(len(transdomain))),
    }


def _pick_da2_reuse_errors(namespace):
    transdomain = namespace["gdf_transdomain"]
    return {
        "check": bool(namespace["check"]),
        "check2": bool(namespace["check2"]),
        "exit_calls": np.str_(";".join(str(code) for code in namespace["sys"].calls)),
        "zarr_exists": bool(Path(namespace["fl_out_zarr"]).exists()),
        "csv_exists": bool(Path(namespace["fl_out_csv"]).exists()),
        "csv_qaqc_exists": bool(Path(namespace["fl_out_csv_qaqc"]).exists()),
        "transdomain": np.str_("none" if transdomain is None else str(len(transdomain))),
    }


_decl_da2_reuse_overwrite = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"overwrite_true": Case(values=_da2_reuse_overwrite_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_ok_zarr = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_ok_zarr": Case(values=_da2_reuse_ok_zarr_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_bad_duplicates = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_bad_duplicates": Case(values=_da2_reuse_bad_duplicates_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_nc_ok = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_nc_ok": Case(values=_da2_reuse_nc_ok_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_no_prior = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"no_prior_with_shape": Case(values=_da2_reuse_no_prior_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_errors = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_export_errors": Case(values=_da2_reuse_errors_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_nc_errors = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_nc_errors": Case(values=_da2_reuse_nc_errors_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_problem_flag = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_zarr_problem": Case(values=_da2_reuse_problem_flag_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_decl_da2_reuse_duplicate_lon = lift(
    _DA2_REUSE,
    supporting=(_DA2_CHECK,),
    cases={"prior_duplicate_longitude": Case(values=_da2_reuse_duplicate_lon_values, build=_da2_reuse_build)},
)(_da2_reuse_prepare)
_DA2_REUSE_OUTPUTS = (
    "check",
    "check2",
    "exit_calls",
    "zarr_exists",
    "csv_exists",
    "csv_qaqc_exists",
    "transdomain",
)


def _da2_reuse_expected(
    *,
    check: bool,
    check2: bool,
    exit_calls: str,
    zarr_exists: bool,
    csv_exists: bool,
    csv_qaqc_exists: bool,
    transdomain: str,
):
    return {
        "check": check,
        "check2": check2,
        "exit_calls": np.str_(exit_calls),
        "zarr_exists": zarr_exists,
        "csv_exists": csv_exists,
        "csv_qaqc_exists": csv_qaqc_exists,
        "transdomain": np.str_(transdomain),
    }


test_da2_reuse_overwrite = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_overwrite,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="overwrite_true",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=False,
        check2=False,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_overwrite)
test_da2_reuse_ok_zarr = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_ok_zarr,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_ok_zarr",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=True,
        check2=True,
        exit_calls="0",
        zarr_exists=True,
        csv_exists=True,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_ok_zarr)
test_da2_reuse_bad_duplicates = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_bad_duplicates,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_bad_duplicates",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=True,
        check2=False,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_bad_duplicates)
test_da2_reuse_nc_ok = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_nc_ok,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_nc_ok",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=True,
        check2=True,
        exit_calls="0",
        zarr_exists=True,
        csv_exists=True,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_nc_ok)
test_da2_reuse_no_prior = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_no_prior,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="no_prior_with_shape",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=False,
        check2=False,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="2",
    ),
)(_pick_da2_reuse_no_prior)
test_da2_reuse_errors = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_errors,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_export_errors",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=False,
        check2=True,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_errors)
test_da2_reuse_nc_errors = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_nc_errors,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_nc_errors",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=False,
        check2=True,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_nc_ok)
test_da2_reuse_problem_flag = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_problem_flag,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_zarr_problem",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=False,
        check2=True,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_errors)
test_da2_reuse_duplicate_lon = equivalence(
    evidence=_evidence(_DA2, 156, 207, "prior output reuse or deletion", "mixed"),
    declaration=_decl_da2_reuse_duplicate_lon,
    new=red_on_arrival.new_side(_DA2_REUSE),
    case="prior_duplicate_longitude",
    licences=dict.fromkeys(_DA2_REUSE_OUTPUTS, Exact()),
    hand_worked=_da2_reuse_expected(
        check=True,
        check2=False,
        exit_calls="",
        zarr_exists=False,
        csv_exists=False,
        csv_qaqc_exists=False,
        transdomain="none",
    ),
)(_pick_da2_reuse_bad_duplicates)


# ---------------------------------------------------------------------------
# _da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py lines 100-133: skip a processed date, redo the last


def _cmbn_already_values():
    return {
        "in_date": "20230115",
        "prior": ["20230115.zarr", "20240115.zarr"],
        "reprocess_last": False,
        "overwrite_all": False,
        "use_subset": False,
    }


def _cmbn_reprocess_values():
    return {
        "in_date": "20240115",
        "prior": ["20230115.zarr", "20240115.zarr", "20230120.zarr"],
        "reprocess_last": True,
        "overwrite_all": False,
        "use_subset": False,
    }


def _cmbn_overwrite_subset_values():
    return {
        "in_date": "20230115",
        "prior": ["20230115.zarr"],
        "reprocess_last": False,
        "overwrite_all": True,
        "use_subset": True,
    }


def _cmbn_build(values, folder):
    out = folder / "out"
    out.mkdir(parents=True, exist_ok=True)
    for name in values["prior"]:
        (out / str(name)).mkdir()
    return {
        "fldr_out_zarr_day": str(out) + "/",
        "in_date": str(values["in_date"]),
        "reprocess_last_existing_indate": bool(values["reprocess_last"]),
        "overwrite_all": bool(values["overwrite_all"]),
        "use_subset_of_files_for_testing": bool(values["use_subset"]),
    }


def _cmbn_prepare(loaded):
    calls = []

    def exit(code=None):
        calls.append(code)

    return {
        "fldr_out_zarr_day": loaded["fldr_out_zarr_day"],
        "in_date": loaded["in_date"],
        "reprocess_last_existing_indate": loaded["reprocess_last_existing_indate"],
        "overwrite_all": loaded["overwrite_all"],
        "use_subset_of_files_for_testing": loaded["use_subset_of_files_for_testing"],
        "glob": glob,
        "Path": Path,
        "sys": types.SimpleNamespace(exit=exit, calls=calls),
    }, {}


def _pick_cmbn_already(namespace):
    return {
        "date_already_processed": bool(namespace["date_already_processed"]),
        "processed_list": np.str_(";".join(namespace["lst_f_dates_processed"])),
        "out_zarr_name": np.str_(Path(namespace["fl_out_zarr"]).name),
        "exited": bool(namespace["sys"].calls),
        "process_date": bool(namespace.get("process_date", False)),
    }


def _pick_cmbn_reprocess(namespace):
    return {
        "date_already_processed": bool(namespace["date_already_processed"]),
        "processed_list": np.str_(";".join(namespace["lst_f_dates_processed"])),
        "out_zarr_name": np.str_(Path(namespace["fl_out_zarr"]).name),
        "exited": bool(namespace["sys"].calls),
        "process_date": bool(namespace.get("process_date", False)),
    }


def _pick_cmbn_overwrite_subset(namespace):
    return {
        "date_already_processed": bool(namespace["date_already_processed"]),
        "processed_list": np.str_(";".join(namespace["lst_f_dates_processed"])),
        "out_zarr_name": np.str_(Path(namespace["fl_out_zarr"]).name),
        "exited": bool(namespace["sys"].calls),
        "process_date": bool(namespace.get("process_date", False)),
    }


_decl_cmbn_already = lift(
    _CMBN_SKIP,
    cases={"already_processed_skipped": Case(values=_cmbn_already_values, build=_cmbn_build)},
)(_cmbn_prepare)
_decl_cmbn_reprocess = lift(
    _CMBN_SKIP,
    cases={"reprocess_last_year": Case(values=_cmbn_reprocess_values, build=_cmbn_build)},
)(_cmbn_prepare)
_decl_cmbn_overwrite_subset = lift(
    _CMBN_SKIP,
    cases={"overwrite_all_subset": Case(values=_cmbn_overwrite_subset_values, build=_cmbn_build)},
)(_cmbn_prepare)
_CMBN_OUTPUTS = (
    "date_already_processed",
    "processed_list",
    "out_zarr_name",
    "exited",
    "process_date",
)


def _cmbn_expected(*, already: bool, processed: str, out_name: str, exited: bool, process_date: bool):
    return {
        "date_already_processed": already,
        "processed_list": np.str_(processed),
        "out_zarr_name": np.str_(out_name),
        "exited": exited,
        "process_date": process_date,
    }


test_cmbn_already = equivalence(
    evidence=_evidence(_CMBN, 100, 133, "skip a processed date, redo the last", "mixed"),
    declaration=_decl_cmbn_already,
    new=red_on_arrival.new_side(_CMBN_SKIP),
    case="already_processed_skipped",
    licences=dict.fromkeys(_CMBN_OUTPUTS, Exact()),
    hand_worked=_cmbn_expected(
        already=True,
        processed="20230115;20240115",
        out_name="20230115.zarr",
        exited=True,
        process_date=False,
    ),
)(_pick_cmbn_already)
test_cmbn_reprocess = equivalence(
    evidence=_evidence(_CMBN, 100, 133, "skip a processed date, redo the last", "mixed"),
    declaration=_decl_cmbn_reprocess,
    new=red_on_arrival.new_side(_CMBN_SKIP),
    case="reprocess_last_year",
    licences=dict.fromkeys(_CMBN_OUTPUTS, Exact()),
    hand_worked=_cmbn_expected(
        already=False,
        processed="20230115",
        out_name="20240115.zarr",
        exited=False,
        process_date=False,
    ),
)(_pick_cmbn_reprocess)
test_cmbn_overwrite_subset = equivalence(
    evidence=_evidence(_CMBN, 100, 133, "skip a processed date, redo the last", "mixed"),
    declaration=_decl_cmbn_overwrite_subset,
    new=red_on_arrival.new_side(_CMBN_SKIP),
    case="overwrite_all_subset",
    licences=dict.fromkeys(_CMBN_OUTPUTS, Exact()),
    hand_worked=_cmbn_expected(
        already=True,
        processed="20230115",
        out_name="20230115_subset.nc",
        exited=False,
        process_date=True,
    ),
)(_pick_cmbn_overwrite_subset)


EXPECTED = [
    reference_values.Expected(declaration=_decl, picker=_picker, case=case, side=side)
    for _decl, _picker, case in (
        (_decl_da2_skip_present, _pick_da2_skip_present, "input_present"),
        (_decl_da2_skip_missing, _pick_da2_skip_missing, "input_missing"),
        (_decl_da2_reuse_overwrite, _pick_da2_reuse_overwrite, "overwrite_true"),
        (_decl_da2_reuse_ok_zarr, _pick_da2_reuse_ok_zarr, "prior_ok_zarr"),
        (_decl_da2_reuse_bad_duplicates, _pick_da2_reuse_bad_duplicates, "prior_bad_duplicates"),
        (_decl_da2_reuse_nc_ok, _pick_da2_reuse_nc_ok, "prior_nc_ok"),
        (_decl_da2_reuse_no_prior, _pick_da2_reuse_no_prior, "no_prior_with_shape"),
        (_decl_da2_reuse_errors, _pick_da2_reuse_errors, "prior_export_errors"),
        (_decl_da2_reuse_nc_errors, _pick_da2_reuse_nc_ok, "prior_nc_errors"),
        (_decl_da2_reuse_problem_flag, _pick_da2_reuse_errors, "prior_zarr_problem"),
        (_decl_da2_reuse_duplicate_lon, _pick_da2_reuse_bad_duplicates, "prior_duplicate_longitude"),
        (_decl_cmbn_already, _pick_cmbn_already, "already_processed_skipped"),
        (_decl_cmbn_reprocess, _pick_cmbn_reprocess, "reprocess_last_year"),
        (_decl_cmbn_overwrite_subset, _pick_cmbn_overwrite_subset, "overwrite_all_subset"),
    )
    for side in ("old", "today")
]


def test_stored_records_are_valid():
    """DR-4: the stored values check is its own test and fails a corpus run when a record is bad."""
    result = reference_values.check(_ROOT, EXPECTED)
    assert isinstance(result, corpus_record.Clean), result
