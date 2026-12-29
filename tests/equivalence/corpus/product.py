"""Equivalence tests of the eight product rows (chunk C6).

The compression setting and the four writers already exist in the product container, so those
five entries are registered as retrofit; the other three rows wait for new code. The daily-file
list is defect (d), corrected by ruling: the old text returns the characters of the folder path
instead of the year's files, and the test holds the hand-worked right value. G12 moved the QC
NetCDF writer and the daily compressed Zarr writer from delivery to the product system after the
design, so their tests live here too.
"""

from __future__ import annotations

import shutil
import time
import types
from pathlib import Path
from typing import Any

import numpy as np

from hydro_fetch.equivalence import corpus_record, reference_values
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.equivalence.reference_values import Expected

ROOT = Path(__file__).resolve().parents[3]

LEGACY = "_old_code_to_refactor"
A2 = f"{LEGACY}/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py"
LOCAL_UTILS = f"{LEGACY}/from_multidriver_swg/_local_utils.py"
UTILS = f"{LEGACY}/hpc/__utils.py"
DC = f"{LEGACY}/hpc/_dc_combining_daily_totals_in_annual_netcdfs.py"
A1 = f"{LEGACY}/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py"
DA3B = f"{LEGACY}/hpc/_da3b_qaqc_preprocessing.py"
DACOMB = f"{LEGACY}/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"

COMPRESSION_ROW = f"{LOCAL_UTILS}:20-25"
COMPRESSION_COPY = f"{UTILS}:70-77"
A2_WRITE = f"{A2}:72-99"
DC_FILES = f"{DC}:23-35"
DC_LOAD = f"{DC}:36-54"
DC_WRITE = f"{DC}:55-66"
A1_ATTRIBUTES = f"{A1}:36-45"
DA3B_WRITE = f"{DA3B}:38-70"
DACOMB_ZARR = f"{DACOMB}:652-691"

_DC_FILES_NAMES = ("20150101_a.nc", "20150101_b.nc", "20150101_qaqc.nc", "20150102_a.nc")


def _evidence(
    path: str,
    first: int,
    last: int,
    capability: str,
    operation_class: str = "elementwise",
    rejected: tuple[str, ...] = (),
) -> Evidence:
    return Evidence(
        path=path,
        start_line=first,
        end_line=last,
        segment_digest=label(RULE, cut_range(ROOT, path, first, last)),
        extraction_method="lifted",
        operation_class=operation_class,
        rejected_arms=RejectedArms(capability, rejected),
        reference_value=None,
        known_limits=(),
    )


# ---------------------------------------------------------------------------
# P1: the Zarr compression encoding (lines 20-25)


def _compression_values(names: tuple[str, ...]):
    def values():
        return {
            "variables": list(names),
            "data": np.arange(len(names) * 6, dtype="float64").reshape(len(names), 1, 2, 3),
            "times": ["2015-01-01T00:00:00"],
            "latitude": np.array([30.0, 31.0], dtype="float64"),
            "longitude": np.array([260.0, 261.0, 262.0], dtype="float64"),
        }

    return values


def _build_compression(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {
            name: (("time", "latitude", "longitude"), values["data"][index])
            for index, name in enumerate(values["variables"])
        },
        coords={
            "time": np.array(values["times"], dtype="datetime64[ns]"),
            "latitude": values["latitude"],
            "longitude": values["longitude"],
        },
    )
    return {"ds": dataset}


@lift(
    COMPRESSION_ROW,
    adapted=True,
    cases={
        "default": Case(
            values=_compression_values(("rainrate",)),
            build=_build_compression,
        ),
        "two_variables": Case(
            values=_compression_values(("rainrate", "snow")),
            build=_build_compression,
        ),
    },
)
def _prepare_compression(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_compression_default(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    encoding = namespace["define_zarr_compression"](loaded["ds"])
    names = sorted(str(name) for name in encoding)
    cnames = []
    clevels = []
    shuffles = []
    for name in names:
        entry = encoding[name]
        if "compressors" in entry:
            codec = entry["compressors"]
            if isinstance(codec, tuple | list):
                codec = codec[0]
        else:
            codec = entry["compressor"]
        shuffle = getattr(codec, "shuffle", None)
        shuffle = getattr(shuffle, "value", shuffle)
        if isinstance(shuffle, int):
            shuffle = {0: "noshuffle", 1: "shuffle", 2: "bitshuffle"}.get(shuffle, str(shuffle))
        cnames.append(str(getattr(codec.cname, "value", codec.cname)))
        clevels.append(int(codec.clevel))
        shuffles.append(str(shuffle))
    return {
        "variables": np.array(names, dtype=str),
        "cnames": np.array(cnames, dtype=str),
        "clevels": np.array(clevels, dtype=np.int64),
        "shuffles": np.array(shuffles, dtype=str),
    }


def _pick_compression_two_variables(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    encoding = namespace["define_zarr_compression"](loaded["ds"])
    names = sorted(str(name) for name in encoding)
    cnames = []
    clevels = []
    shuffles = []
    for name in names:
        entry = encoding[name]
        if "compressors" in entry:
            codec = entry["compressors"]
            if isinstance(codec, tuple | list):
                codec = codec[0]
        else:
            codec = entry["compressor"]
        shuffle = getattr(codec, "shuffle", None)
        shuffle = getattr(shuffle, "value", shuffle)
        if isinstance(shuffle, int):
            shuffle = {0: "noshuffle", 1: "shuffle", 2: "bitshuffle"}.get(shuffle, str(shuffle))
        cnames.append(str(getattr(codec.cname, "value", codec.cname)))
        clevels.append(int(codec.clevel))
        shuffles.append(str(shuffle))
    return {
        "variables": np.array(names, dtype=str),
        "cnames": np.array(cnames, dtype=str),
        "clevels": np.array(clevels, dtype=np.int64),
        "shuffles": np.array(shuffles, dtype=str),
    }


def _hand_worked_compression(names: tuple[str, ...]):
    def check(outputs):
        return bool(
            list(np.asarray(outputs["variables"]).tolist()) == list(names)
            and np.array_equal(np.asarray(outputs["cnames"]), np.array(["zstd"] * len(names)))
            and np.array_equal(np.asarray(outputs["clevels"]), np.array([5] * len(names), dtype=np.int64))
            and np.array_equal(np.asarray(outputs["shuffles"]), np.array(["shuffle"] * len(names)))
        )

    return check


test_zarr_compression_default = equivalence(
    _evidence(LOCAL_UTILS, 20, 25, "Zarr compression encoding", rejected=(COMPRESSION_COPY,)),
    declaration=_prepare_compression,
    new=red.new_side(COMPRESSION_ROW),
    verdicts={COMPRESSION_COPY: "discard"},
    licences={},
    hand_worked=_hand_worked_compression(("rainrate",)),
    case="default",
)(_pick_compression_default)


test_zarr_compression_two_variables = equivalence(
    _evidence(LOCAL_UTILS, 20, 25, "Zarr compression encoding", rejected=(COMPRESSION_COPY,)),
    declaration=_prepare_compression,
    new=red.new_side(COMPRESSION_ROW),
    verdicts={COMPRESSION_COPY: "discard"},
    licences={},
    hand_worked=_hand_worked_compression(("rainrate", "snow")),
    case="two_variables",
)(_pick_compression_two_variables)


# ---------------------------------------------------------------------------
# P2: the AORC Zarr write (lines 72-99)


def _a2_write_values():
    rainrate = np.arange(12.0, dtype="float64").reshape(3, 2, 2)
    rainrate[1, 0, 1] = np.nan
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T06:00:00", "2015-01-01T12:00:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "rainrate": rainrate,
    }


def _build_a2_write(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rainrate"])},
        coords={
            "time": np.array(values["times"], dtype="datetime64[ns]"),
            "latitude": values["latitude"],
            "longitude": values["longitude"],
        },
    )
    return {"ds": dataset, "path": str(folder / "aorc.zarr")}


@lift(
    A2_WRITE,
    supporting=(COMPRESSION_ROW,),
    adapted=True,
    cases={"default": Case(values=_a2_write_values, build=_build_a2_write)},
)
def _prepare_a2_write(loaded):
    return {
        "ds_aorc_rainfall_1979_to_now": loaded["ds"],
        "f_aorc_data": loaded["path"],
    }, {}


def _pick_a2_write(namespace):
    import xarray as xr

    dataset = xr.open_zarr(namespace["f_aorc_data"])
    extra = [name for name in dataset.coords if str(name).startswith("hf_")]
    if extra:
        dataset = dataset.drop_vars(extra)
    data = dataset["rainrate"].load()
    entry = dataset["rainrate"].encoding
    if "compressors" in entry:
        codec = entry["compressors"]
        if isinstance(codec, tuple | list):
            codec = codec[0]
    else:
        codec = entry["compressor"]
    shuffle = getattr(codec, "shuffle", None)
    shuffle = getattr(shuffle, "value", shuffle)
    if isinstance(shuffle, int):
        shuffle = {0: "noshuffle", 1: "shuffle", 2: "bitshuffle"}.get(shuffle, str(shuffle))
    return {
        "rainrate": data,
        "compressor": np.array([str(getattr(codec.cname, "value", codec.cname))], dtype=str),
        "level": np.array([int(codec.clevel)], dtype=np.int64),
        "shuffle": np.array([str(shuffle)], dtype=str),
    }


def _hand_worked_a2_write(outputs):
    expected = np.arange(12.0, dtype="float64").reshape(3, 2, 2)
    expected[1, 0, 1] = np.nan
    data = np.asarray(outputs["rainrate"].values)
    return bool(
        np.array_equal(data, expected, equal_nan=True)
        and str(np.asarray(outputs["compressor"]).tolist()[0]) == "zstd"
        and int(np.asarray(outputs["level"]).tolist()[0]) == 5
        and str(np.asarray(outputs["shuffle"]).tolist()[0]) == "shuffle"
    )


test_a2_write_zarr = equivalence(
    _evidence(A2, 72, 99, "write AORC rain to a compressed Zarr store"),
    declaration=_prepare_a2_write,
    new=red.new_side(A2_WRITE),
    licences={},
    hand_worked=_hand_worked_a2_write,
    case="default",
)(_pick_a2_write)


# ---------------------------------------------------------------------------
# P3: the daily-file list (lines 23-35), defect (d)


def _dc_files_values():
    return {
        "in_date": "20150101",
        "names": list(_DC_FILES_NAMES),
    }


def _build_dc_files(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    for name in values["names"]:
        (folder / name).touch()
    prefix = str(folder) + "/"
    return {
        "prefix": prefix,
        "argv": ["script", values["in_date"], prefix, prefix, prefix],
    }


@lift(DC_FILES, cases={"qaqc_present": Case(values=_dc_files_values, build=_build_dc_files)})
def _prepare_dc_files(loaded):
    return {
        "sys": types.SimpleNamespace(argv=loaded["argv"]),
    }, {"builtins._hydro_fetch_case": loaded}


def _pick_dc_files(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    prefix = str(loaded["prefix"])

    def normalise(value):
        return str(value).replace(prefix, "<folder>/")

    raw = "".join(str(item) for item in namespace["f_in_nc"])
    return {
        "in_date": np.array([str(namespace["in_date"])], dtype=str),
        "file_list": np.array(list(normalise(raw)), dtype=str),
        "yearly_zarr": np.array([normalise(namespace["fl_out_zar"])], dtype=str),
        "daily_netcdf": np.array([normalise(namespace["f_out_nc_daily"])], dtype=str),
    }


def _right_file_list(output, value):
    if output != "file_list":
        return False
    expected = sorted(
        f"<folder>/{name}" for name in _DC_FILES_NAMES if name.startswith("20150101") and "qaqc" not in name.lower()
    )
    got = sorted(str(item) for item in np.asarray(value, dtype=str).tolist())
    return got == expected


test_dc_file_list = equivalence(
    _evidence(DC, 23, 35, "list a year's daily NetCDF inputs"),
    declaration=_prepare_dc_files,
    new=red.new_side(DC_FILES),
    licences={},
    right=_right_file_list,
    case="qaqc_present",
)(_pick_dc_files)


# ---------------------------------------------------------------------------
# P4: loading and concatenating the daily files (lines 36-54)


def _dc_load_values():
    return {
        "in_date": "20150101",
        "times": ["2015-01-01T00:00:00", "2015-01-02T00:00:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "rainrate": np.array(
            [[[1.0, 2.0], [3.0, 4.0]], [[5.0, 6.0], [7.0, 8.0]]],
            dtype="float64",
        ),
    }


def _build_dc_load(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    files = []
    for index in range(len(values["times"])):
        dataset = xr.Dataset(
            {"rainrate": (("time", "latitude", "longitude"), values["rainrate"][index][None, :, :])},
            coords={
                "time": np.array([values["times"][index]], dtype="datetime64[ns]"),
                "latitude": values["latitude"],
                "longitude": values["longitude"],
            },
            attrs={"source": "invented", "common": "yes", "tag": f"day{index}"},
        )
        path = folder / f"{index}.nc"
        dataset.to_netcdf(path)
        files.append(str(path))
    return {"files": files, "in_date": values["in_date"]}


@lift(DC_LOAD, cases={"two_days": Case(values=_dc_load_values, build=_build_dc_load)})
def _prepare_dc_load(loaded):
    import xarray as xr

    return {
        "xr": xr,
        "f_in_nc": loaded["files"],
        "in_date": loaded["in_date"],
        "sys": types.SimpleNamespace(argv=[]),
    }, {}


def _pick_dc_load(namespace):
    dataset = namespace["ds"]
    data = dataset["rainrate"].load()
    attrs = np.array([f"{key}={value}" for key, value in sorted(dataset.attrs.items())], dtype=str)
    return {"rainrate": data, "dataset_attrs": attrs}


test_dc_load_concat = equivalence(
    _evidence(DC, 36, 54, "load and concatenate daily NetCDF files"),
    declaration=_prepare_dc_load,
    new=red.new_side(DC_LOAD),
    licences={},
    case="two_days",
)(_pick_dc_load)


# ---------------------------------------------------------------------------
# P5: writing the annual NetCDF through a temporary Zarr (lines 55-66)


def _dc_write_values():
    rainrate = np.arange(8.0, dtype="float64").reshape(2, 2, 2)
    rainrate[0, 1, 0] = np.nan
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-02T00:00:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "rainrate": rainrate,
        "chnk_sz": "5000MB",
    }


def _build_dc_write(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rainrate"])},
        coords={
            "time": np.array(values["times"], dtype="datetime64[ns]"),
            "latitude": values["latitude"],
            "longitude": values["longitude"],
        },
    )
    return {
        "ds": dataset,
        "yearly_zarr": str(folder / "20150101_yearly.zarr"),
        "daily_netcdf": str(folder / "20150101.nc"),
        "chnk_sz": values["chnk_sz"],
    }


@lift(DC_WRITE, cases={"default": Case(values=_dc_write_values, build=_build_dc_write)})
def _prepare_dc_write(loaded):
    import xarray as xr

    return {
        "ds": loaded["ds"],
        "fl_out_zar": loaded["yearly_zarr"],
        "f_out_nc_daily": loaded["daily_netcdf"],
        "chnk_sz": loaded["chnk_sz"],
        "time": time,
        "xr": xr,
        "shutil": shutil,
    }, {}


def _pick_dc_write(namespace):
    import xarray as xr

    dataset = xr.open_dataset(namespace["f_out_nc_daily"])
    extra = [name for name in dataset.coords if str(name).startswith("hf_")]
    if extra:
        dataset = dataset.drop_vars(extra)
    data = dataset["rainrate"].load()
    encoding = dataset["rainrate"].encoding
    return {
        "rainrate": data,
        "zlib": np.array([bool(encoding["zlib"])]),
        "complevel": np.array([int(encoding["complevel"])], dtype=np.int64),
        "shuffle": np.array([bool(encoding["shuffle"])]),
    }


test_dc_write_netcdf = equivalence(
    _evidence(DC, 55, 66, "write a daily NetCDF through a temporary Zarr"),
    declaration=_prepare_dc_write,
    new=red.new_side(DC_WRITE),
    licences={},
    case="default",
)(_pick_dc_write)


# ---------------------------------------------------------------------------
# P6: the QC NetCDF writer with optional Zarr staging (lines 38-70)


def _da3b_write_values(through_zarr: bool):
    def values():
        rainrate = np.arange(8.0, dtype="float64").reshape(2, 2, 2)
        rainrate[0, 0, 1] = np.nan
        return {
            "times": ["2015-01-01T00:00:00", "2015-01-02T00:00:00"],
            "latitude": np.array([30.0, 31.0], dtype="float64"),
            "longitude": np.array([260.0, 261.0], dtype="float64"),
            "rainrate": rainrate,
            "write_zarr_first": through_zarr,
        }

    return values


def _build_da3b_write(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rainrate"])},
        coords={
            "time": np.array(values["times"], dtype="datetime64[ns]"),
            "latitude": values["latitude"],
            "longitude": values["longitude"],
        },
    )
    return {
        "ds": dataset,
        "path": str(folder / "20150101.nc"),
        "write_zarr_first": bool(values["write_zarr_first"]),
    }


@lift(
    DA3B_WRITE,
    adapted=True,
    cases={
        "plain": Case(values=_da3b_write_values(False), build=_build_da3b_write),
        "through_zarr": Case(values=_da3b_write_values(True), build=_build_da3b_write),
    },
)
def _prepare_da3b_write(loaded):
    import shutil
    import time

    import xarray as xr

    def spatial_resampling(*args, **kwargs):
        raise RuntimeError("the Stage IV resolution copy is dropped")

    return {
        "time": time,
        "xr": xr,
        "shutil": shutil,
        "spatial_resampling": spatial_resampling,
    }, {"builtins._hydro_fetch_case": loaded}


def _pick_da3b_plain(namespace):
    import builtins

    import xarray as xr

    loaded = vars(builtins)["_hydro_fetch_case"]
    namespace["write_netcdf"](loaded["ds"], loaded["path"], write_zarr_first=loaded["write_zarr_first"])
    dataset = xr.open_dataset(loaded["path"])
    extra = [name for name in dataset.coords if str(name).startswith("hf_")]
    if extra:
        dataset = dataset.drop_vars(extra)
    data = dataset["rainrate"].load()
    encoding = dataset["rainrate"].encoding
    return {
        "rainrate": data,
        "zlib": np.array([bool(encoding["zlib"])]),
        "complevel": np.array([int(encoding["complevel"])], dtype=np.int64),
        "shuffle": np.array([bool(encoding["shuffle"])]),
    }


def _pick_da3b_through_zarr(namespace):
    import builtins

    import xarray as xr

    loaded = vars(builtins)["_hydro_fetch_case"]
    namespace["write_netcdf"](loaded["ds"], loaded["path"], write_zarr_first=loaded["write_zarr_first"])
    dataset = xr.open_dataset(loaded["path"])
    extra = [name for name in dataset.coords if str(name).startswith("hf_")]
    if extra:
        dataset = dataset.drop_vars(extra)
    data = dataset["rainrate"].load()
    encoding = dataset["rainrate"].encoding
    return {
        "rainrate": data,
        "zlib": np.array([bool(encoding["zlib"])]),
        "complevel": np.array([int(encoding["complevel"])], dtype=np.int64),
        "shuffle": np.array([bool(encoding["shuffle"])]),
    }


def _hand_worked_da3b(outputs):
    expected = np.arange(8.0, dtype="float64").reshape(2, 2, 2)
    expected[0, 0, 1] = np.nan
    data = np.asarray(outputs["rainrate"].values)
    return bool(
        np.array_equal(data, expected, equal_nan=True)
        and bool(np.asarray(outputs["zlib"]).tolist()[0])
        and int(np.asarray(outputs["complevel"]).tolist()[0]) == 4
        and bool(np.asarray(outputs["shuffle"]).tolist()[0])
    )


test_da3b_write_plain = equivalence(
    _evidence(DA3B, 38, 70, "write a QC dataset to NetCDF with optional Zarr staging"),
    declaration=_prepare_da3b_write,
    new=red.new_side(DA3B_WRITE),
    licences={},
    hand_worked=_hand_worked_da3b,
    case="plain",
)(_pick_da3b_plain)


test_da3b_write_through_zarr = equivalence(
    _evidence(DA3B, 38, 70, "write a QC dataset to NetCDF with optional Zarr staging"),
    declaration=_prepare_da3b_write,
    new=red.new_side(DA3B_WRITE),
    licences={},
    hand_worked=_hand_worked_da3b,
    case="through_zarr",
)(_pick_da3b_through_zarr)


# ---------------------------------------------------------------------------
# P7: the daily compressed Zarr write (lines 652-691)


def _dacomb_zarr_values():
    rainrate = np.arange(8.0, dtype="float64").reshape(2, 2, 2)
    rainrate[0, 1, 0] = np.nan
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-02T00:00:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "rainrate": rainrate,
    }


def _build_dacomb_zarr(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rainrate"])},
        coords={
            "time": np.array(values["times"], dtype="datetime64[ns]"),
            "latitude": values["latitude"],
            "longitude": values["longitude"],
        },
    )
    return {"ds": dataset, "path": str(folder / "daily.zarr")}


@lift(DACOMB_ZARR, adapted=True, cases={"default": Case(values=_dacomb_zarr_values, build=_build_dacomb_zarr)})
def _prepare_dacomb_zarr(loaded):
    import time

    import zarr

    def keep(value, *args, **kwargs):
        return value

    return {
        "ds_comb": loaded["ds"],
        "v_lats_most_recent": None,
        "v_lons_most_recent": None,
        "lst_problems": None,
        "process_for_rainyday": keep,
        "remove_vars": keep,
        "zarr": zarr,
        "time": time,
        "show_progress_bar": False,
        "ProgressBar": None,
        "fl_out_zarr": loaded["path"],
    }, {}


def _pick_dacomb_zarr(namespace):
    import xarray as xr

    dataset = xr.open_zarr(namespace["fl_out_zarr"])
    extra = [name for name in dataset.coords if str(name).startswith("hf_")]
    if extra:
        dataset = dataset.drop_vars(extra)
    data = dataset["rainrate"].load()
    entry = dataset["rainrate"].encoding
    if "compressors" in entry:
        codec = entry["compressors"]
        if isinstance(codec, tuple | list):
            codec = codec[0]
    else:
        codec = entry["compressor"]
    shuffle = getattr(codec, "shuffle", None)
    shuffle = getattr(shuffle, "value", shuffle)
    if isinstance(shuffle, int):
        shuffle = {0: "noshuffle", 1: "shuffle", 2: "bitshuffle"}.get(shuffle, str(shuffle))
    return {
        "rainrate": data,
        "compressor": np.array([str(getattr(codec.cname, "value", codec.cname))], dtype=str),
        "level": np.array([int(codec.clevel)], dtype=np.int64),
        "shuffle": np.array([str(shuffle)], dtype=str),
    }


def _hand_worked_dacomb_zarr(outputs):
    expected = np.arange(8.0, dtype="float64").reshape(2, 2, 2)
    expected[0, 1, 0] = np.nan
    data = np.asarray(outputs["rainrate"].values)
    return bool(
        np.array_equal(data, expected, equal_nan=True)
        and str(np.asarray(outputs["compressor"]).tolist()[0]) == "zstd"
        and int(np.asarray(outputs["level"]).tolist()[0]) == 5
        and str(np.asarray(outputs["shuffle"]).tolist()[0]) == "shuffle"
    )


test_dacomb_write_zarr = equivalence(
    _evidence(DACOMB, 652, 691, "write the daily compressed Zarr"),
    declaration=_prepare_dacomb_zarr,
    new=red.new_side(DACOMB_ZARR),
    licences={},
    hand_worked=_hand_worked_dacomb_zarr,
    case="default",
)(_pick_dacomb_zarr)


# ---------------------------------------------------------------------------
# P8: the resampled rainfall attributes (lines 36-45)


def _a1_attributes_values():
    return {
        "times": ["2015-01-01T00:00:00"],
        "old_attrs": {"source": "invented", "team": "hpc"},
        "new_attrs": {"stale": "yes"},
        "rainrate": np.array([2.5], dtype="float64"),
        "tstep": "monthly",
        "desc": "totals",
        "units": "mm",
    }


def _build_a1_attributes(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    mrms = xr.Dataset(
        {"rainrate": (("time",), np.array([1.0], dtype="float64"))},
        coords={"time": np.array(values["times"], dtype="datetime64[ns]")},
        attrs=dict(values["old_attrs"]),
    )
    new_ds = xr.Dataset(
        {"rainrate": (("time",), values["rainrate"])},
        coords={"time": np.array(values["times"], dtype="datetime64[ns]")},
        attrs=dict(values["new_attrs"]),
    )
    return {
        "mrms": mrms,
        "new_ds": new_ds,
        "tstep": values["tstep"],
        "desc": values["desc"],
        "units": values["units"],
    }


@lift(A1_ATTRIBUTES, cases={"default": Case(values=_a1_attributes_values, build=_build_a1_attributes)})
def _prepare_a1_attributes(loaded):
    return {"mrms": loaded["mrms"]}, {"builtins._hydro_fetch_case": loaded}


def _pick_a1_attributes(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["add_attributes"](loaded["new_ds"], loaded["tstep"], loaded["desc"], loaded["units"])
    attrs = result.rainrate.attrs
    dataset_attrs = np.array([f"{key}={value}" for key, value in sorted(result.attrs.items())], dtype=str)
    return {
        "rainrate": result.rainrate.load(),
        "long_name": np.array([str(attrs["long_name"])], dtype=str),
        "short_name": np.array([str(attrs["short_name"])], dtype=str),
        "units": np.array([str(attrs["units"])], dtype=str),
        "description": np.array([str(attrs["description"])], dtype=str),
        "dataset_attrs": dataset_attrs,
    }


test_a1_attributes = equivalence(
    _evidence(A1, 36, 45, "label resampled rainfall attributes"),
    declaration=_prepare_a1_attributes,
    new=red.new_side(A1_ATTRIBUTES),
    licences={},
    case="default",
)(_pick_a1_attributes)


EXPECTED: list[Expected] = (
    [
        Expected(_prepare_compression, picker, case, side)
        for case, picker in (
            ("default", _pick_compression_default),
            ("two_variables", _pick_compression_two_variables),
        )
        for side in ("old", "today")
    ]
    + [Expected(_prepare_a2_write, _pick_a2_write, "default", side) for side in ("old", "today")]
    + [Expected(_prepare_dc_files, _pick_dc_files, "qaqc_present", side) for side in ("old", "today")]
    + [Expected(_prepare_dc_load, _pick_dc_load, "two_days", side) for side in ("old", "today")]
    + [Expected(_prepare_dc_write, _pick_dc_write, "default", side) for side in ("old", "today")]
    + [
        Expected(_prepare_da3b_write, picker, case, side)
        for case, picker in (
            ("plain", _pick_da3b_plain),
            ("through_zarr", _pick_da3b_through_zarr),
        )
        for side in ("old", "today")
    ]
    + [Expected(_prepare_dacomb_zarr, _pick_dacomb_zarr, "default", side) for side in ("old", "today")]
    + [Expected(_prepare_a1_attributes, _pick_a1_attributes, "default", side) for side in ("old", "today")]
)


def test_stored_records_are_valid():
    """DR-4: the stored values check is its own test and fails a corpus run when a record is bad."""
    result = reference_values.check(ROOT, EXPECTED)
    assert isinstance(result, corpus_record.Clean), result
