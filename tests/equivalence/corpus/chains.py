"""Equivalence tests of the three legacy chains (chunk C7, DR-14).

Each chain runs the legacy pieces of one script in their file order, on small invented inputs,
up to the file the script writes. The written file is opened and its time, grid, missing values
and data are returned as named outputs, so the comparison sees all four together. The legacy
chain is always checked against answers worked out by hand. The new half waits like any other
test until the chain's systems are released and new code is registered.

The three chains:

- ``daily_mrms_combination`` runs ``_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py`` from the files
  and reference grid through loading, grid checking, processing and the daily Zarr write.
- ``bias_correction`` runs ``_da2_resampling_to_same_tstep.py`` from its settings and reuse
  checks through clipping, chunk estimation, bias correction, diagnostics and the pipeline
  export.
- ``hourly_to_daily_totals`` runs ``_db_resampling_to_hourly_and_daily_timesteps.py`` from its
  sub-hourly input to the hourly and daily NetCDF files.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values, register
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import Clean
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.equivalence.reference_values import Expected

ROOT = Path(__file__).resolve().parents[3]

LEGACY = "_old_code_to_refactor"
CMBN = f"{LEGACY}/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"
DA2 = f"{LEGACY}/hpc/_da2_resampling_to_same_tstep.py"
DB = f"{LEGACY}/hpc/_db_resampling_to_hourly_and_daily_timesteps.py"
UTILS = f"{LEGACY}/hpc/__utils.py"

CMBN_SKIP = f"{CMBN}:100-133"
CMBN_FILES = f"{CMBN}:134-168"
CMBN_TIMESTEP = f"{CMBN}:169-181"
CMBN_LOAD = f"{CMBN}:182-410"
CMBN_CENTER = f"{CMBN}:411-428"
CMBN_PROCESS = f"{CMBN}:429-651"
CMBN_WRITE = f"{CMBN}:652-691"

DA2_SETTINGS = f"{DA2}:1-96"
DA2_PATHS = f"{DA2}:115-139"
DA2_DUPLICATES = f"{DA2}:140-155"
DA2_REUSE = f"{DA2}:156-207"
DA2_CLIP = f"{DA2}:208-214"
DA2_DOMAIN = f"{DA2}:215-220"
DA2_CHUNKS = f"{DA2}:221-265"
DA2_BIAS = f"{DA2}:266-449"
DA2_DIAGNOSTICS = f"{DA2}:450-558"
DA2_PIPELINE = f"{DA2}:559-863"
UTILS_COMPRESSION = f"{UTILS}:70-77"
UTILS_RESAMPLE = f"{UTILS}:105-134"
UTILS_REMOVE = f"{UTILS}:135-152"

DB_ROW = f"{DB}:30-124"

#: Each chain's pieces (in the script's order) and the systems those pieces belong to.
CHAINS: dict[str, dict[str, tuple[str, ...]]] = {
    "daily_mrms_combination": {
        "items": (
            CMBN_SKIP,
            CMBN_FILES,
            CMBN_TIMESTEP,
            CMBN_LOAD,
            CMBN_CENTER,
            CMBN_PROCESS,
            CMBN_WRITE,
            UTILS_REMOVE,
        ),
        "systems": ("fitness", "normalization", "orchestration", "product"),
    },
    "bias_correction": {
        "items": (
            DA2_SETTINGS,
            DA2_PATHS,
            DA2_DUPLICATES,
            DA2_REUSE,
            DA2_CLIP,
            DA2_DOMAIN,
            DA2_CHUNKS,
            DA2_BIAS,
            DA2_DIAGNOSTICS,
            DA2_PIPELINE,
            UTILS_COMPRESSION,
            UTILS_RESAMPLE,
        ),
        "systems": ("correction", "fitness", "orchestration", "product", "query", "resampling"),
    },
    "hourly_to_daily_totals": {
        "items": (DB_ROW,),
        "systems": ("resampling",),
    },
}


def all_systems_released(systems: tuple[str, ...], root: Path | None = None) -> bool:
    """True when every named system has at least one plan and all its plans are complete."""
    base = ROOT if root is None else Path(root)
    records = {record.name: record.complete for record in register.system_records(base)}
    return bool(systems) and all(records.get(name) is True for name in systems)


def systems_of_items(items: tuple[str, ...], root: Path | None = None) -> tuple[str, ...]:
    """The sorted systems of the register rows of the named legacy items."""
    base = ROOT if root is None else Path(root)
    wanted = set(items)
    found: set[str] = set()
    for legacy_path, file in register.register_files(base).items():
        for row in register.read_file(file, legacy_path):
            if row.item.key in wanted:
                system = row.get("system")
                if system:
                    found.add(str(system))
    return tuple(sorted(found))


def chain_table(root: Path | None = None) -> dict[str, Callable[[Any], Mapping[str, Any]]]:
    """The chain table read from ``tests/equivalence/new_code/chains.py``, keyed by chain name.

    An entry is registered there with ``@chain_entry("<chain name>")`` from
    ``hydro_fetch.equivalence.red_on_arrival``. A table that does not import, a double entry, or
    an entry naming a chain that is not declared here raises :class:`TableError`.
    """
    base = ROOT if root is None else Path(root)
    path = base / red.NEW_CODE / f"{red.CHAIN_TABLE}.py"
    if not path.is_file():
        return {}
    try:
        module = reference_values.load_module_file(path, prefix="_chain_table")
    except Exception as error:
        raise red.TableError(f"{path}: the chain table does not import: {type(error).__name__}: {error}") from error
    recorded = vars(module).get(red.CHAIN_ENTRIES_ATTRIBUTE, [])
    if not isinstance(recorded, list):
        raise red.TableError(f"{path}: {red.CHAIN_ENTRIES_ATTRIBUTE} must be a list")
    entries: dict[str, Callable[[Any], Mapping[str, Any]]] = {}
    for raw in recorded:
        if not (isinstance(raw, tuple) and len(raw) == 2):
            raise red.TableError(f"{path}: an entry must be (chain name, function)")
        name, function = raw
        if not isinstance(name, str) or not callable(function):
            raise red.TableError(f"{path}: an entry must be (chain name, function)")
        if name in entries:
            raise red.TableError(f"{path}: double entry for chain {name!r}")
        if name not in CHAINS:
            raise red.TableError(f"{path}: {name!r} is not a declared chain")
        entries[name] = function
    return entries


def chain_waiting(name: str, systems: tuple[str, ...], root: Path | None = None) -> bool:
    """True when a chain's new half must wait: no chain entry, or a named system not yet released."""
    return chain_table(root).get(name) is None or not all_systems_released(systems, root)


def _chain_new(name: str, systems: tuple[str, ...]):
    """The new half of one chain, read from the chain table and never from an item table."""

    def new(inputs: Any) -> Mapping[str, Any]:
        if not all_systems_released(systems):
            raise report.NotRegisteredError(
                report.Blame(
                    "NEW-WRONG",
                    f"chain {name} counts for a release only when every system it names is released: "
                    f"{', '.join(systems)}",
                    party="new code",
                )
            )
        function = chain_table().get(name)
        if function is None:
            raise report.NotRegisteredError(
                report.Blame("NEW-WRONG", f"no chain table entry registers new code for chain {name}", party="new code")
            )
        outputs = function(inputs)
        if not isinstance(outputs, Mapping):
            raise TypeError(f"the chain table entry for {name} must return a mapping of named outputs")
        return dict(outputs)

    return new


def _mark_chain_waiting(test: Any, name: str, systems: tuple[str, ...], item: str) -> Any:
    """Mark the chain waiting when an item entry exists (so conftest adds no wait mark) and it waits."""
    if chain_waiting(name, systems) and red.registered(ROOT, item):
        return pytest.mark.xfail(
            strict=True,
            raises=report.NewWrongError,
            reason=f"no chain table entry registers new code for chain {name}",
        )(test)
    return test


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


# ---------------------------------------------------------------------------
# Chain 1: daily MRMS combination (_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py)


def _cmbn_chain_values():
    times = np.arange(
        np.datetime64("2020-01-01T00:00:00"), np.datetime64("2020-01-02T00:00:00"), np.timedelta64(5, "m")
    ).astype("datetime64[s]")
    steps = len(times)
    rainrate = np.zeros((steps, 2, 2), dtype="float64")
    for index in range(steps):
        rainrate[index, 0, 0] = 0.5 * index
        rainrate[index, 0, 1] = 0.5 * index + 1.0
        rainrate[index, 1, 0] = 0.5 * index + 2.0
        rainrate[index, 1, 1] = 0.5 * index + 3.0
    rainrate[0, 0, 0] = -1.0
    rainrate[5, 1, 1] = 9500.0
    rainrate[10, 0, 1] = np.nan
    return {"times": times, "rainrate": rainrate}


def _cmbn_chain_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    mesonet = folder / "mesonet"
    nssl = folder / "nssl"
    quant = folder / "quant"
    all_files = folder / "all"
    out = folder / "out"
    for directory in (mesonet, nssl, quant, all_files, out):
        directory.mkdir(parents=True, exist_ok=True)
    names = ["mesonet_20200101-000000.grib2", "mesonet_20200101-120000.grib2"]
    times = values["times"]
    rain = values["rainrate"]
    half = len(times) // 2
    bounds = [(0, half), (half, len(times))]
    datasets = {}
    for name, (start, stop) in zip(names, bounds, strict=True):
        for directory in (mesonet, all_files):
            (directory / name).write_bytes(b"placeholder")
        stamp = times[start:stop]
        datasets[name] = xr.Dataset(
            {
                "unknown": (("time", "latitude", "longitude"), rain[start:stop]),
                "surface": (("time", "latitude", "longitude"), np.zeros((stop - start, 2, 2), dtype="float64")),
            },
            coords={
                "time": stamp,
                "latitude": np.array([30.0, 31.0], dtype="float64"),
                "longitude": np.array([260.0, 261.0], dtype="float64"),
                "heightAboveSea": ("time", np.zeros(stop - start, dtype="float64")),
                "valid_time": ("time", stamp),
                "step": ("time", np.zeros(stop - start, dtype="timedelta64[m]")),
            },
        )
    reference = xr.Dataset(
        {"unknown": (("time", "latitude", "longitude"), rain[:1])},
        coords={
            "time": times[:1],
            "latitude": np.array([30.0, 31.0], dtype="float64"),
            "longitude": np.array([260.0, 261.0], dtype="float64"),
        },
    )
    return {
        "datasets": datasets,
        "reference": reference,
        "paths": {
            "in_date": "20200101",
            "fldr_mesonet_grib": str(mesonet / "*.grib2"),
            "fldr_nssl_grib": str(nssl / "*.grib2"),
            "fldr_mesonet_nc_frm_png": str(quant / "*.nc"),
            "fldr_mesonet_grib_all": str(all_files / "*.grib2"),
            "fldr_out_zarr_day": str(out) + "/",
        },
    }


@lift(
    CMBN_WRITE,
    supporting=(CMBN_SKIP, CMBN_FILES, CMBN_TIMESTEP, CMBN_LOAD, CMBN_CENTER, CMBN_PROCESS, UTILS_REMOVE),
    adapted=True,
    cases={"chain": Case(values=_cmbn_chain_values, build=_cmbn_chain_build)},
)
def _prepare_cmbn_chain(loaded):
    import gc
    import gzip
    import os
    import shutil
    import sys
    import time
    import types
    import urllib.request
    from glob import glob
    from pathlib import Path

    import cfgrib
    import xarray as xr
    import zarr
    from scipy import stats

    datasets = loaded["datasets"]
    reference = loaded["reference"]
    paths = loaded["paths"]

    def open_dataset(path, **kwargs):
        name = Path(path).name
        if name in datasets:
            return datasets[name]
        return reference

    def open_file(path, **kwargs):
        return types.SimpleNamespace()

    names = {
        "in_date": paths["in_date"],
        "fldr_mesonet_grib": paths["fldr_mesonet_grib"],
        "fldr_nssl_grib": paths["fldr_nssl_grib"],
        "fldr_mesonet_nc_frm_png": paths["fldr_mesonet_nc_frm_png"],
        "fldr_mesonet_grib_all": paths["fldr_mesonet_grib_all"],
        "fldr_out_zarr_day": paths["fldr_out_zarr_day"],
        "use_quantized_data": False,
        "use_subset_of_files_for_testing": False,
        "subset_size": 0,
        "reprocess_last_existing_indate": False,
        "overwrite_all": False,
        "s_nw_corner_lat": 31.0,
        "s_nw_corner_lon": 260.0,
        "s_se_corner_lat": 30.0,
        "s_se_corner_lon": 261.0,
        "coords_to_delete": ["step", "heightAboveSea", "valid_time"],
        "attrs_to_delete": ["source", "problems"],
        "Path": Path,
        "glob": glob,
        "os": os,
        "sys": sys,
        "xr": xr,
        "np": np,
        "pd": pd,
        "time": time,
        "stats": stats,
        "shutil": shutil,
        "gzip": gzip,
        "urllib": urllib,
        "gc": gc,
        "cfgrib": cfgrib,
        "zarr": zarr,
        "show_progress_bar": False,
        "ProgressBar": None,
    }
    return names, {"xarray.open_dataset": open_dataset, "cfgrib.open_file": open_file}


def _pick_cmbn_chain(namespace):
    import numpy as np
    import xarray as xr

    dataset = xr.open_zarr(namespace["fl_out_zarr"])
    data = dataset["rainrate"].load()
    values = np.asarray(data.values, dtype="float64")
    return {
        "rainrate": values,
        "time": np.asarray(dataset["time"].values).astype("datetime64[s]"),
        "latitude": np.asarray(dataset["latitude"].values, dtype="float64"),
        "longitude": np.asarray(dataset["longitude"].values, dtype="float64"),
        "missing": np.isnan(values),
    }


def _hand_worked_cmbn_chain(outputs):
    import numpy as np

    rainrate = np.asarray(outputs["rainrate"], dtype="float64")
    expected_times = [
        str(item)
        for item in np.arange(
            np.datetime64("2020-01-01T00:00:00"),
            np.datetime64("2020-01-02T00:00:00"),
            np.timedelta64(5, "m"),
        ).astype("datetime64[s]")
    ]
    expected_missing = {(0, 0, 0), (5, 1, 1), (10, 0, 1)}
    missing = np.asarray(outputs["missing"], dtype=bool)
    missing_places = {(int(i), int(j), int(k)) for i, j, k in zip(*np.where(missing), strict=True)}
    return bool(
        rainrate.shape == (288, 2, 2)
        and np.isclose(rainrate[4, 0, 0], 2.0)
        and np.isclose(rainrate[7, 0, 1], 4.5)
        and np.isclose(rainrate[9, 1, 0], 6.5)
        and np.isclose(rainrate[287, 1, 1], 146.5)
        and missing_places == expected_missing
        and list(np.asarray(outputs["latitude"], dtype="float64")) == [30.5, 31.5]
        and list(np.asarray(outputs["longitude"], dtype="float64")) == [259.5, 260.5]
        and [str(item) for item in outputs["time"]] == expected_times
    )


test_chain_daily_mrms_combination = equivalence(
    _evidence(CMBN, 429, 651, "daily MRMS combination chain", "mixed"),
    declaration=_prepare_cmbn_chain,
    new=_chain_new("daily_mrms_combination", CHAINS["daily_mrms_combination"]["systems"]),
    licences={},
    hand_worked=_hand_worked_cmbn_chain,
    case="chain",
)(_pick_cmbn_chain)
test_chain_daily_mrms_combination = _mark_chain_waiting(
    test_chain_daily_mrms_combination,
    "daily_mrms_combination",
    CHAINS["daily_mrms_combination"]["systems"],
    CMBN_PROCESS,
)


# ---------------------------------------------------------------------------
# Chain 2: bias correction (_da2_resampling_to_same_tstep.py)


def _da2_chain_values():
    base = np.array([[0.0, 2.0], [1.0, 4.0]], dtype="float64")
    mrms = np.stack([base, base])
    ref = np.array([[[4.0, 6.0], [2.0, 8.0]], [[2.0, 2.0], [3.0, 4.0]]], dtype="float64")
    return {
        "mrms_times": ["2015-01-01T01:00:00", "2015-01-01T02:00:00"],
        "mrms_lat": np.array([30.25, 30.75], dtype="float64"),
        "mrms_lon": np.array([260.25, 260.75], dtype="float64"),
        "mrms": mrms,
        "aorc_times": ["2015-01-01T01:00:00", "2015-01-01T02:00:00"],
        "aorc_lat": np.array([30.25, 30.75], dtype="float64"),
        "aorc_lon": np.array([-99.75, -99.25], dtype="float64"),
        "aorc": ref,
    }


def _da2_chain_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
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
    in_dir = folder / "in"
    in_dir.mkdir()
    mrms.to_zarr(str(in_dir / "20150101.zarr"), mode="w")
    aorc_path = folder / "aorc" / "data" / "2015_aorc.zarr"
    aorc_path.parent.mkdir(parents=True)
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
    for name in ("out", "scratch", "csv"):
        (folder / name).mkdir()
    return {
        "in_date": "20150101",
        "fldr_zarr_fullres_daily": str(in_dir) + "/",
        "fldr_zarr_fullres_daily_constant_tstep": str(folder / "out") + "/",
        "fldr_scratch_zarr": str(folder / "scratch") + "/",
        "fldr_scratch_csv": str(folder / "csv") + "/",
        "fldr_bias_crxn_ref": str(folder / "aorc"),
        "f_shp_sst_transom": None,
    }


@lift(
    DA2_PIPELINE,
    supporting=(
        UTILS_COMPRESSION,
        UTILS_RESAMPLE,
        DA2_SETTINGS,
        DA2_PATHS,
        DA2_DUPLICATES,
        DA2_REUSE,
        DA2_CLIP,
        DA2_DOMAIN,
        DA2_CHUNKS,
        DA2_BIAS,
        DA2_DIAGNOSTICS,
    ),
    adapted=True,
    cases={"chain": Case(values=_da2_chain_values, build=_da2_chain_build)},
)
def _prepare_da2_chain(loaded):
    import types

    def process_dans_stageiv(ds_ref, ds_mrms):
        raise RuntimeError("the stageiv reference branch is not built in this case")

    names = {
        "in_date": loaded["in_date"],
        "fldr_zarr_fullres_daily": loaded["fldr_zarr_fullres_daily"],
        "fldr_zarr_fullres_daily_constant_tstep": loaded["fldr_zarr_fullres_daily_constant_tstep"],
        "fldr_scratch_zarr": loaded["fldr_scratch_zarr"],
        "fldr_scratch_csv": loaded["fldr_scratch_csv"],
        "fldr_bias_crxn_ref": loaded["fldr_bias_crxn_ref"],
        "f_shp_sst_transom": loaded["f_shp_sst_transom"],
        "crxn_upper_bound": 20,
        "crxn_lower_bound": 0.01,
        "lst_quants": [0.1, 0.5, 0.9],
        "process_dans_stageiv": process_dans_stageiv,
    }
    return names, {"__utils": types.SimpleNamespace(__all__=())}


def _pick_da2_chain(namespace):
    import numpy as np
    import xarray as xr

    dataset = xr.open_dataset(namespace["fl_out_zarr"], engine="zarr").load()

    def named(name):
        return np.asarray(dataset[name].load().values, dtype="float64")

    filled = named("rainrate")
    return {
        "filled_rainrate": filled,
        "correction_factor_mean": named("mean_daily_correction_factor"),
        "daily_total": named("mrms_biascorrected_daily_totals_mm"),
        "ref_fill_total": named("total_ref_fillvalues_mm"),
        "hours_of_ref_fill": named("hours_of_ref_fillvalues"),
        "time": np.asarray(dataset["time"].values).astype("datetime64[s]"),
        "latitude": np.asarray(dataset["latitude"].values, dtype="float64"),
        "longitude": np.asarray(dataset["longitude"].values, dtype="float64"),
        "bias_corrected": np.asarray(dataset["bias_corrected"].values).astype(bool),
        "missing": np.isnan(filled),
    }


def _hand_worked_da2_chain(outputs):
    import numpy as np

    filled = np.asarray(outputs["filled_rainrate"], dtype="float64")
    factor = np.asarray(outputs["correction_factor_mean"], dtype="float64")
    daily = np.asarray(outputs["daily_total"], dtype="float64")
    ref_fill = np.asarray(outputs["ref_fill_total"], dtype="float64")
    hours = np.asarray(outputs["hours_of_ref_fill"], dtype="float64")
    expected_filled = np.array([[[[4.0, 6.0], [2.0, 8.0]], [[2.0, 2.0], [3.0, 4.0]]]], dtype="float64")
    expected_factor = np.array([[[np.nan, 2.0], [2.5, 1.5]]], dtype="float64")
    expected_daily = np.array([[[72.0, 96.0], [60.0, 144.0]]], dtype="float64")
    expected_ref_fill = np.array([[[72.0, 0.0], [0.0, 0.0]]], dtype="float64")
    expected_hours = np.array([[[2.0, 0.0], [0.0, 0.0]]], dtype="float64")
    return bool(
        filled.shape == (1, 2, 2, 2)
        and np.allclose(filled, expected_filled, equal_nan=True)
        and np.allclose(factor, expected_factor, equal_nan=True)
        and np.allclose(daily, expected_daily, equal_nan=True)
        and np.allclose(ref_fill, expected_ref_fill, equal_nan=True)
        and np.allclose(hours, expected_hours, equal_nan=True)
        and list(np.asarray(outputs["latitude"], dtype="float64")) == [30.25, 30.75]
        and list(np.asarray(outputs["longitude"], dtype="float64")) == [260.25, 260.75]
        and [str(item) for item in outputs["time"]] == ["2015-01-01T01:00:00", "2015-01-01T02:00:00"]
        and list(np.asarray(outputs["bias_corrected"], dtype=bool)) == [True]
        and not bool(np.asarray(outputs["missing"]).any())
    )


test_chain_bias_correction = equivalence(
    _evidence(DA2, 559, 863, "bias-correction chain to the written zarr", "reduction"),
    declaration=_prepare_da2_chain,
    new=_chain_new("bias_correction", CHAINS["bias_correction"]["systems"]),
    licences={},
    hand_worked=_hand_worked_da2_chain,
    case="chain",
)(_pick_da2_chain)
test_chain_bias_correction = _mark_chain_waiting(
    test_chain_bias_correction,
    "bias_correction",
    CHAINS["bias_correction"]["systems"],
    DA2_PIPELINE,
)


# ---------------------------------------------------------------------------
# Chain 3: hourly to daily totals (_db_resampling_to_hourly_and_daily_timesteps.py)


def _db_chain_values():
    stamps = [
        (pd.Timestamp("2015-06-01 00:00") + pd.Timedelta(minutes=15 * index)).strftime("%Y-%m-%dT%H:%M:%S")
        for index in range(96)
    ]
    rows = []
    for index in range(96):
        hour = index // 4
        value = 1.0 + hour
        if 6 <= hour <= 9:
            value = np.nan
        rows.append(np.full((2, 2), value, dtype="float64"))
    return {"times": stamps, "rates": np.stack(rows)}


def _db_chain_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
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
    dataset.to_netcdf(in_prefix + "20150601.nc")
    return {
        "argv": [
            "script",
            "20150601",
            in_prefix,
            zarr_prefix,
            hourly_prefix,
            daily_prefix,
            csv_prefix,
        ]
    }


_DB_CHAIN_CASE = Case(values=_db_chain_values, build=_db_chain_build)


# The item's ruling entry names the case "gaps" that the resampling test declares for its own
# inputs; the decorator validates a ruling's cases against every declaration of the item, so the
# chain names the ruled case beside its own "chain" case.
@lift(DB_ROW, adapted=True, cases={"chain": _DB_CHAIN_CASE, "gaps": _DB_CHAIN_CASE})
def _prepare_db_chain(loaded):
    import shutil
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
    }, {}


def _pick_db_chain(namespace):
    import numpy as np
    import xarray as xr

    hourly = xr.open_dataset(namespace["f_out_nc_hrly"])["rainrate"].load()
    daily = xr.open_dataset(namespace["f_out_nc_daily"])["rainrate"].load()
    hourly_values = np.asarray(hourly.values, dtype="float64")
    daily_values = np.asarray(daily.values, dtype="float64")
    return {
        "hourly_total": hourly_values,
        "daily_total": daily_values,
        "hourly_time": np.asarray(hourly["time"].values).astype("datetime64[s]"),
        "daily_time": np.asarray(daily["time"].values).astype("datetime64[s]"),
        "hourly_latitude": np.asarray(hourly["latitude"].values, dtype="float64"),
        "hourly_longitude": np.asarray(hourly["longitude"].values, dtype="float64"),
        "daily_latitude": np.asarray(daily["latitude"].values, dtype="float64"),
        "daily_longitude": np.asarray(daily["longitude"].values, dtype="float64"),
        "hourly_missing": np.isnan(hourly_values),
        "daily_missing": np.isnan(daily_values),
    }


def _hand_worked_db_chain(outputs):
    import numpy as np

    hourly = np.asarray(outputs["hourly_total"], dtype="float64")
    daily = np.asarray(outputs["daily_total"], dtype="float64")
    expected_hours = np.array([np.nan if 6 <= hour <= 9 else 1.0 + hour for hour in range(24)])
    present = np.array([1.0 + hour for hour in range(24) if not 6 <= hour <= 9])
    expected_daily = float(present.mean() * 24.0)
    expected_times = [
        str(item)
        for item in np.arange(
            np.datetime64("2015-06-01T00:00:00"),
            np.datetime64("2015-06-02T00:00:00"),
            np.timedelta64(1, "h"),
        ).astype("datetime64[s]")
    ]
    return bool(
        hourly.shape == (24, 2, 2)
        and daily.shape == (1, 2, 2)
        and np.allclose(hourly[:, 0, 0], expected_hours, equal_nan=True)
        and np.allclose(hourly[:, 1, 1], expected_hours, equal_nan=True)
        and np.allclose(daily[:, 0, 0], expected_daily)
        and list(np.asarray(outputs["hourly_latitude"], dtype="float64")) == [30.0, 31.0]
        and list(np.asarray(outputs["hourly_longitude"], dtype="float64")) == [260.0, 261.0]
        and list(np.asarray(outputs["daily_latitude"], dtype="float64")) == [30.0, 31.0]
        and list(np.asarray(outputs["daily_longitude"], dtype="float64")) == [260.0, 261.0]
        and [str(item) for item in outputs["hourly_time"]] == expected_times
        and [str(item) for item in outputs["daily_time"]] == ["2015-06-01T00:00:00"]
        and bool(np.asarray(outputs["hourly_missing"])[6:10].all())
        and int(np.asarray(outputs["hourly_missing"]).sum()) == 16
        and not bool(np.asarray(outputs["daily_missing"]).any())
    )


test_chain_hourly_to_daily_totals = equivalence(
    _evidence(DB, 30, 124, "hourly and daily time-step totals chain", "resampling"),
    declaration=_prepare_db_chain,
    new=_chain_new("hourly_to_daily_totals", CHAINS["hourly_to_daily_totals"]["systems"]),
    licences={},
    hand_worked=_hand_worked_db_chain,
    case="chain",
)(_pick_db_chain)
test_chain_hourly_to_daily_totals = _mark_chain_waiting(
    test_chain_hourly_to_daily_totals,
    "hourly_to_daily_totals",
    CHAINS["hourly_to_daily_totals"]["systems"],
    DB_ROW,
)


EXPECTED: list[Expected] = (
    [Expected(_prepare_cmbn_chain, _pick_cmbn_chain, "chain", side) for side in ("old", "today")]
    + [Expected(_prepare_da2_chain, _pick_da2_chain, "chain", side) for side in ("old", "today")]
    + [Expected(_prepare_db_chain, _pick_db_chain, "chain", side) for side in ("old", "today")]
)


def test_each_chain_names_the_systems_of_its_pieces():
    """DR-14: each chain names its systems, derived from the register rows of its pieces."""
    known = {record.name for record in register.system_records(ROOT)}
    for name, chain in CHAINS.items():
        systems = chain["systems"]
        assert systems, name
        assert set(systems) <= known, name
        assert set(systems) == set(systems_of_items(chain["items"])), name


def test_a_chain_counts_for_a_release_only_when_all_its_systems_are_released(tmp_path):
    """DR-14: every named system must be complete for the chain to count."""
    register_dir = tmp_path / "tests" / "equivalence" / "register"
    register_dir.mkdir(parents=True)
    (register_dir / "systems.toml").write_text(
        '[[system]]\nname = "alpha"\nsentence = "First."\ncomplete = true\n'
        '[[system]]\nname = "beta"\nsentence = "Second."\ncomplete = false\n',
        encoding="utf-8",
    )
    assert all_systems_released(("alpha",), tmp_path) is True
    assert all_systems_released(("alpha", "beta"), tmp_path) is False
    assert all_systems_released(("alpha", "absent"), tmp_path) is False


def test_stored_records_are_valid():
    """DR-4: the stored values check is its own test and fails a corpus run when a record is bad."""
    result = reference_values.check(ROOT, EXPECTED)
    assert isinstance(result, Clean), result
