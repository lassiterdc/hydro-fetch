"""Equivalence tests of the correction rows (chunk C3): constants, settings and bias correction."""

from __future__ import annotations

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
DA2 = "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py"

CONSTANTS = f"{UTILS}:35-69"
SETTINGS = f"{DA2}:1-96"
BIAS = f"{DA2}:266-449"
PIPELINE = f"{DA2}:559-863"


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


# ---- C1: hard-coded correction bounds, quantiles and grid corners ----


def _constants_values():
    return {}


def _constants_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {}


@lift(CONSTANTS, cases={"default": Case(values=_constants_values, build=_constants_build)})
def _prepare_constants(loaded):
    return {}, {}


def _pick_constants(namespace):
    return {
        "correction_factor_bounds": np.array(
            [namespace["crxn_lower_bound"], namespace["crxn_upper_bound"]], dtype="float64"
        ),
        "quantiles": np.asarray(namespace["lst_quants"], dtype="float64"),
        "removed_coords": np.asarray(namespace["coords_to_delete"], dtype=str),
        "removed_attrs": np.asarray(namespace["attrs_to_delete"], dtype=str),
        "grid_corners": np.array(
            [
                namespace["s_nw_corner_lat"],
                namespace["s_nw_corner_lon"],
                namespace["s_se_corner_lat"],
                namespace["s_se_corner_lon"],
            ],
            dtype="float64",
        ),
        "target_tstep": np.array([namespace["target_tstep"]], dtype="float64"),
        "chunk_sizes": np.asarray(
            [
                namespace["da_chnk_sz"],
                namespace["db_chnk_sz"],
                namespace["dc_chnk_sz"],
                namespace["ha_chnk_sz"],
                namespace["hb_chnk_sz"],
                namespace["i_chnk_sz"],
            ],
            dtype=str,
        ),
        "chunk_space": np.array([namespace["i_chnk_sz_space"]], dtype="float64"),
        "cbar_percentile": np.array([namespace["cbar_percentile"]], dtype="float64"),
        "nearest_int_for_rounding": np.array([namespace["nearest_int_for_rounding"]], dtype="float64"),
        "grid_counts": np.array([namespace["num_lats"], namespace["num_lons"]], dtype="float64"),
    }


test_correction_constants = equivalence(
    _evidence(UTILS, 35, 69, "correction constants and bounds", "elementwise"),
    declaration=_prepare_constants,
    new=red.new_side(CONSTANTS),
    licences={},
)(_pick_constants)


# ---- C2: bias-correction settings of the 2-minute target pipeline ----


def _settings_values():
    return {}


def _settings_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {}


@lift(SETTINGS, cases={"default": Case(values=_settings_values, build=_settings_build)})
def _prepare_settings(loaded):
    import types

    return {}, {"__utils": types.SimpleNamespace(__all__=())}


def _pick_settings(namespace):
    return {
        "bias_correction_reference": np.asarray([namespace["bias_correction_reference"]], dtype=str),
        "target_tstep_min": np.array([namespace["target_tstep_min"]], dtype="int64"),
        "tsteps_per_day": np.array([namespace["tsteps_per_day"]], dtype="int64"),
        "tsteps_per_hr": np.array([namespace["tsteps_per_hr"]], dtype="float64"),
        "days_per_chunk": np.array([namespace["days_per_chunk"]], dtype="float64"),
        "space_chunk_size": np.array([namespace["space_chunk_size"]], dtype="int64"),
        "overwrite_existing_outputs": np.array([namespace["overwrite_existing_outputs"]], dtype=bool),
        "final_output_type": np.asarray([namespace["final_output_type"]], dtype=str),
        "write_ncs_to_scratch_folder": np.array([namespace["write_ncs_to_scratch_folder"]], dtype=bool),
    }


test_bias_settings = equivalence(
    _evidence(DA2, 1, 96, "bias correction target and reference settings", "elementwise"),
    declaration=_prepare_settings,
    new=red.new_side(SETTINGS),
    licences={},
)(_pick_settings)


# ---- C3: bounded hourly bias correction and reference fill ----


def _bias_values():
    base = np.array(
        [
            [0.0, 1.5, 2.0, 2.5],
            [1.0, 1.25, 1.75, 2.25],
            [0.5, 1.75, 2.25, 2.75],
            [1.5, 2.0, 2.5, 3.0],
        ],
        dtype="float64",
    )
    mrms = np.stack([np.where(base > 0, base + 0.5 * hour, 0.0) for hour in range(4)])
    ref = np.array(
        [
            [[100.0, 0.001], [0.0, 3.0]],
            [[2.0, 4.0], [0.5, 5.0]],
        ],
        dtype="float64",
    )
    return {
        "mrms_times": [
            "2015-01-01T00:00:00",
            "2015-01-01T00:30:00",
            "2015-01-01T01:00:00",
            "2015-01-01T01:30:00",
        ],
        "mrms_lat": np.array([30.25, 30.75, 31.25, 31.75], dtype="float64"),
        "mrms_lon": np.array([260.25, 260.75, 261.25, 261.75], dtype="float64"),
        "mrms": mrms,
        "ref_times": ["2015-01-01T00:00:00", "2015-01-01T01:00:00"],
        "ref_lat": np.array([30.5, 31.5], dtype="float64"),
        "ref_lon": np.array([260.5, 261.5], dtype="float64"),
        "ref": ref,
    }


def _build_bias(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    mrms = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["mrms"])},
        coords={
            "time": pd.to_datetime(values["mrms_times"]).astype("datetime64[ns]"),
            "latitude": values["mrms_lat"],
            "longitude": values["mrms_lon"],
        },
    )
    ref = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["ref"])},
        coords={
            "time": pd.to_datetime(values["ref_times"]).astype("datetime64[ns]"),
            "latitude": values["ref_lat"],
            "longitude": values["ref_lon"],
        },
    )
    scratch = folder / "zarrs"
    scratch.mkdir(parents=True, exist_ok=True)
    return {
        "ds_mrms": mrms,
        "ds_ref": ref,
        "lst_tmp_files_to_delete": [],
        "scratch_prefix": str(scratch) + "/",
        "in_date": "20150101",
    }


@lift(
    BIAS,
    supporting=(
        f"{UTILS}:70-77",
        f"{UTILS}:105-134",
        f"{DA2}:215-220",
        f"{DA2}:221-265",
    ),
    adapted=True,
    cases={"default": Case(values=_bias_values, build=_build_bias)},
)
def _prepare_bias(loaded):
    import gc
    import importlib
    import sys
    import time

    import numpy as np
    import xarray as xr

    importlib.import_module("rioxarray")
    import dask

    dask.config.set(scheduler="synchronous")

    return (
        {
            "xr": xr,
            "np": np,
            "gc": gc,
            "sys": sys,
            "time": time,
            "fldr_scratch_zarr": loaded["scratch_prefix"],
            "in_date": loaded["in_date"],
            "start_time": 0.0,
            "crxn_upper_bound": 20,
            "crxn_lower_bound": 0.01,
        },
        {"builtins._hydro_fetch_case": loaded},
    )


def _hand_worked_bias(outputs):
    import numpy as np

    hourly_to_ref = np.asarray(outputs["hourly_to_ref_rainrate"].values)
    factor = np.asarray(outputs["correction_factor_rainrate"].values)
    ref_fill = np.asarray(outputs["ref_fill_rainrate"].values)
    filled = np.asarray(outputs["filled_rainrate"].values)
    return bool(
        np.allclose(
            hourly_to_ref[0],
            np.array([[1.125, 2.375], [1.6875, 2.875]], dtype="float64"),
        )
        and np.allclose(
            np.array([factor[0, 0, 0], factor[0, 0, 2], factor[2, 0, 0], factor[2, 2, 2]]),
            np.array([20.0, 0.01, 1.0666666666666667, 1.2903225806451613], dtype="float64"),
        )
        and np.allclose(ref_fill[:, 0, 0], np.array([100.0, 100.0, 2.0, 2.0]))
        and np.allclose(filled[0, 0, 1], 30.0)
        and np.allclose(filled[:, 0, 0], np.array([100.0, 100.0, 2.0, 2.0]))
    )


def _pick_bias(namespace):
    import builtins
    import importlib

    importlib.import_module("rioxarray")
    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["bias_correct_and_fill_mrms"](
        loaded["ds_mrms"], loaded["ds_ref"], loaded["lst_tmp_files_to_delete"]
    )
    filled, hourly_to_ref, ref, factor, ref_fill, temporary = result
    return {
        "filled_rainrate": filled["rainrate"].load(),
        "hourly_to_ref_rainrate": hourly_to_ref["rainrate"].load(),
        "correction_factor_rainrate": factor["rainrate"].load(),
        "ref_fill_rainrate": ref_fill["rainrate"].load(),
    }


test_bias_correction = equivalence(
    _evidence(DA2, 266, 449, "hourly bounded bias correction", "reduction"),
    declaration=_prepare_bias,
    new=red.new_side(BIAS),
    licences={},
    hand_worked=_hand_worked_bias,
)(_pick_bias)


# ---- C4: the 2-minute bias-corrected 24-hour pipeline ----


def _pipeline_values():
    base = np.array(
        [
            [0.0, 1.5],
            [1.0, 1.25],
        ],
        dtype="float64",
    )
    steps = [
        "2015-01-01T01:00:00",
        "2015-01-01T02:00:00",
    ]
    mrms = np.stack([np.where(base > 0, base + 0.25 * index, 0.0) for index in range(len(steps))])
    aorc = np.array(
        [
            [[2.0, 4.0], [3.0, 5.0]],
            [[1.0, 2.0], [2.5, 4.5]],
        ],
        dtype="float64",
    )
    return {
        "mrms_times": steps,
        "mrms_lat": np.array([30.25, 30.75], dtype="float64"),
        "mrms_lon": np.array([260.25, 260.75], dtype="float64"),
        "mrms": mrms,
        "aorc_times": ["2015-01-01T01:00:00", "2015-01-01T02:00:00"],
        "aorc_lat": np.array([30.25, 30.75], dtype="float64"),
        "aorc_lon": np.array([-99.75, -99.25], dtype="float64"),
        "aorc": aorc,
    }


def _build_pipeline(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    mrms = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["mrms"])},
        coords={
            "time": pd.to_datetime(values["mrms_times"]).astype("datetime64[ns]"),
            "latitude": values["mrms_lat"],
            "longitude": values["mrms_lon"],
        },
        attrs={
            "time_step_min": "2min",
            "grid_spacing": 0.5,
            "gridcell_feature_represented_by_coordinate": "center",
        },
    )
    mrms_path = str(folder / "input.zarr")
    mrms.to_zarr(mrms_path, mode="w")
    aorc_path = folder / "aorc" / "data" / "2015_aorc.zarr"
    aorc_path.parent.mkdir(parents=True, exist_ok=True)
    aorc = xr.Dataset(
        {"APCP_surface": (("time", "latitude", "longitude"), values["aorc"])},
        coords={
            "time": pd.to_datetime(values["aorc_times"]).astype("datetime64[ns]"),
            "latitude": values["aorc_lat"],
            "longitude": values["aorc_lon"],
        },
    )
    aorc["APCP_surface"].attrs["units"] = "kg/m^2"
    aorc.to_zarr(str(aorc_path), mode="w")
    scratch = folder / "scratch"
    scratch.mkdir()
    return {
        "fl_in_zarr": mrms_path,
        "fl_out_zarr": str(folder / "out.zarr"),
        "fl_out_csv": str(folder / "perf.csv"),
        "fl_out_csv_qaqc": str(folder / "qaqc.csv"),
        "fldr_scratch_zarr": str(scratch) + "/",
        "fldr_bias_crxn_ref": str(folder / "aorc"),
        "in_date": "20150101",
    }


@lift(
    PIPELINE,
    supporting=(
        f"{UTILS}:70-77",
        f"{UTILS}:105-134",
        f"{DA2}:208-214",
        f"{DA2}:215-220",
        f"{DA2}:221-265",
        f"{DA2}:266-449",
        f"{DA2}:450-558",
    ),
    adapted=True,
    cases={"default": Case(values=_pipeline_values, build=_build_pipeline)},
)
def _prepare_pipeline(loaded):
    import ast
    import gc
    import importlib
    import shutil
    import sys
    import time
    from glob import glob
    from pathlib import Path

    import numpy as np
    import pandas as pd
    import xarray as xr

    importlib.import_module("rioxarray")
    import dask

    dask.config.set(scheduler="synchronous")

    def process_dans_stageiv(ds_ref, ds_mrms):
        raise RuntimeError("the stageiv reference branch is not built in this case")

    return {
        "xr": xr,
        "np": np,
        "pd": pd,
        "shutil": shutil,
        "sys": sys,
        "gc": gc,
        "time": time,
        "Path": Path,
        "ast": ast,
        "glob": glob,
        "fldr_scratch_zarr": loaded["fldr_scratch_zarr"],
        "in_date": loaded["in_date"],
        "start_time": 0.0,
        "crxn_upper_bound": 20,
        "crxn_lower_bound": 0.01,
        "bias_correction_reference": "aorc",
        "target_tstep_min": 2,
        "days_per_chunk": 1.0 / 24.0,
        "space_chunk_size": 100,
        "final_output_type": "zarr",
        "write_ncs_to_scratch_folder": False,
        "performance": {},
        "lst_quants": [0.1, 0.5, 0.9],
        "fl_in_zarr": loaded["fl_in_zarr"],
        "fl_out_zarr": loaded["fl_out_zarr"],
        "fl_out_csv": loaded["fl_out_csv"],
        "fl_out_csv_qaqc": loaded["fl_out_csv_qaqc"],
        "fldr_bias_crxn_ref": loaded["fldr_bias_crxn_ref"],
        "gdf_transdomain": None,
        "process_dans_stageiv": process_dans_stageiv,
    }


def _hand_worked_pipeline(outputs):
    import numpy as np

    expected = {
        "filled_rainrate": np.array([[[[2.0, 4.0], [3.0, 5.0]], [[1.0, 2.0], [2.5, 4.5]]]], dtype="float64"),
        "correction_factor_mean": np.array([[[np.nan, 1.9047619047619047], [2.5, 3.5]]], dtype="float64"),
        "daily_total": np.array([[[36.0, 72.0], [66.0, 114.0]]], dtype="float64"),
        "ref_fill_total": np.array([[[36.0, 0.0], [0.0, 0.0]]], dtype="float64"),
        "hours_of_ref_fill": np.array([[[2.0, 0.0], [0.0, 0.0]]], dtype="float64"),
    }
    for name, want in expected.items():
        got = np.asarray(outputs[name].values, dtype="float64")
        if got.shape != want.shape or not np.allclose(got, want, rtol=1e-12, atol=1e-12, equal_nan=True):
            return False
    return True


def _pick_pipeline(namespace):
    import importlib

    import xarray as xr

    importlib.import_module("rioxarray")
    dataset = xr.open_dataset(namespace["fl_out_zarr"], engine="zarr").load()

    def named(name):
        value = dataset[name].load()
        value.attrs = {}
        return value

    return {
        "filled_rainrate": named("rainrate"),
        "correction_factor_mean": named("mean_daily_correction_factor"),
        "daily_total": named("mrms_biascorrected_daily_totals_mm"),
        "ref_fill_total": named("total_ref_fillvalues_mm"),
        "hours_of_ref_fill": named("hours_of_ref_fillvalues"),
    }


test_bias_pipeline = equivalence(
    _evidence(DA2, 559, 863, "bias-corrected 2-minute pipeline", "reduction"),
    declaration=_prepare_pipeline,
    new=red.new_side(PIPELINE),
    licences={},
    hand_worked=_hand_worked_pipeline,
)(_pick_pipeline)


EXPECTED: list[Expected] = (
    [Expected(_prepare_constants, _pick_constants, "default", side) for side in ("old", "today")]
    + [Expected(_prepare_settings, _pick_settings, "default", side) for side in ("old", "today")]
    + [Expected(_prepare_bias, _pick_bias, "default", side) for side in ("old", "today")]
    + [Expected(_prepare_pipeline, _pick_pipeline, "default", side) for side in ("old", "today")]
)
