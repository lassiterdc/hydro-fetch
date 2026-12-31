"""Table of new code for the product system.

The compression setting and the container writers already exist in
``hydro_fetch.product.container``, so those entries are marked ``retrofit=True``. The other entries
call code written after their tests: joining pieces of a series, listing the stored products of
given days, and the unit on each variable of a product.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from hydro_fetch.equivalence.red_on_arrival import entry

COMPRESSION_ROW = "_old_code_to_refactor/from_multidriver_swg/_local_utils.py:20-25"
A2_WRITE = "_old_code_to_refactor/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py:72-99"
DC_WRITE = "_old_code_to_refactor/hpc/_dc_combining_daily_totals_in_annual_netcdfs.py:55-66"
DA3B_WRITE = "_old_code_to_refactor/hpc/_da3b_qaqc_preprocessing.py:38-70"
DACOMB_ZARR = "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:652-691"


def _codec_fields(codec):
    cname = getattr(codec.cname, "value", codec.cname)
    shuffle = getattr(codec, "shuffle", None)
    shuffle = getattr(shuffle, "value", shuffle)
    if isinstance(shuffle, int):
        shuffle = {0: "noshuffle", 1: "shuffle", 2: "bitshuffle"}.get(shuffle, str(shuffle))
    return str(cname), int(codec.clevel), str(shuffle)


def _strip_record_coords(dataset):
    extra = [name for name in dataset.coords if str(name).startswith("hf_")]
    return dataset.drop_vars(extra) if extra else dataset


@entry(COMPRESSION_ROW, retrofit=True)
def _compression(inputs):
    from hydro_fetch.product import container

    dataset = inputs["ds"]
    names = sorted(str(name) for name in dataset.data_vars)
    codec = container.COMPRESSION["zarr"]["compressors"][0]
    cname, clevel, shuffle = _codec_fields(codec)
    return {
        "variables": np.array(names, dtype=str),
        "cnames": np.array([cname] * len(names), dtype=str),
        "clevels": np.array([clevel] * len(names), dtype=np.int64),
        "shuffles": np.array([shuffle] * len(names), dtype=str),
    }


@entry(A2_WRITE, retrofit=True)
def _a2_write(inputs):
    from hydro_fetch.product import container

    path = Path(inputs["path"])
    container.write_zarr(inputs["ds"], path, fields={}, record="equivalence")
    opened = _strip_record_coords(container.read_zarr(path))
    data = opened["rainrate"].load()
    codecs = opened["rainrate"].encoding.get("compressors")
    codec = codecs[0] if isinstance(codecs, tuple | list) else codecs
    cname, clevel, shuffle = _codec_fields(codec)
    return {
        "rainrate": data,
        "compressor": np.array([cname], dtype=str),
        "level": np.array([clevel], dtype=np.int64),
        "shuffle": np.array([shuffle], dtype=str),
    }


@entry(DC_WRITE, retrofit=True)
def _dc_write(inputs):
    from hydro_fetch.product import container

    path = Path(inputs["daily_netcdf"])
    container.write_netcdf(inputs["ds"], path, fields={}, record="equivalence")
    opened = _strip_record_coords(container.read_netcdf(path))
    data = opened["rainrate"].load()
    encoding = opened["rainrate"].encoding
    return {
        "rainrate": data,
        "zlib": np.array([bool(encoding["zlib"])]),
        "complevel": np.array([int(encoding["complevel"])], dtype=np.int64),
        "shuffle": np.array([bool(encoding["shuffle"])]),
    }


@entry(DA3B_WRITE, retrofit=True)
def _da3b_write(inputs):
    from hydro_fetch.product import container

    path = Path(inputs["path"])
    container.write_netcdf(inputs["ds"], path, fields={}, record="equivalence")
    opened = _strip_record_coords(container.read_netcdf(path))
    data = opened["rainrate"].load()
    encoding = opened["rainrate"].encoding
    return {
        "rainrate": data,
        "zlib": np.array([bool(encoding["zlib"])]),
        "complevel": np.array([int(encoding["complevel"])], dtype=np.int64),
        "shuffle": np.array([bool(encoding["shuffle"])]),
    }


@entry(DACOMB_ZARR, retrofit=True)
def _dacomb_write(inputs):
    from hydro_fetch.product import container

    path = Path(inputs["path"])
    container.write_zarr(inputs["ds"], path, fields={}, record="equivalence")
    opened = _strip_record_coords(container.read_zarr(path))
    data = opened["rainrate"].load()
    codecs = opened["rainrate"].encoding.get("compressors")
    codec = codecs[0] if isinstance(codecs, tuple | list) else codecs
    cname, clevel, shuffle = _codec_fields(codec)
    return {
        "rainrate": data,
        "compressor": np.array([cname], dtype=str),
        "level": np.array([clevel], dtype=np.int64),
        "shuffle": np.array([shuffle], dtype=str),
    }


DC_FILES = "_old_code_to_refactor/hpc/_dc_combining_daily_totals_in_annual_netcdfs.py:23-35"
DC_LOAD = "_old_code_to_refactor/hpc/_dc_combining_daily_totals_in_annual_netcdfs.py:36-54"
AT_GAGES = "_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py:69-145"


@entry(DC_LOAD)
def _dc_load(inputs):
    from hydro_fetch.product import container
    from hydro_fetch.product.series import join_in_time

    joined = join_in_time([container.read_netcdf(path) for path in inputs["files"]])
    attrs = np.array([f"{key}={value}" for key, value in sorted(joined.attrs.items())], dtype=str)
    return {"rainrate": joined["rainrate"].load(), "dataset_attrs": attrs}


@entry(AT_GAGES, lines=((120, 136),))
def _at_gages_store(inputs):
    import xarray as xr

    from hydro_fetch.product import container
    from hydro_fetch.product.series import join_in_time

    rain = [xr.open_zarr(path)[["rainrate"]] for path in inputs["lst_f_mrms"]]
    path = Path(inputs["fldr_out_zarr"]) / "joined.zarr"
    container.write_zarr(join_in_time(rain, labels=("bias_corrected",)), path, fields={}, record="equivalence")
    opened = container.read_zarr(path)
    return {
        "rain_times": np.datetime_as_string(opened["time"].values, unit="s"),
        "rain_bias_corrected": opened["bias_corrected"].values,
        "rainrate": opened["rainrate"].values,
    }


def _registry(home, options, products, mock):
    """Let products of the made-up source be emitted while the block runs."""
    return mock.patch.object(options, "REGISTRY_PATH", products.write_registry(home))


@entry(DC_FILES)
def _dc_files(inputs):
    import tempfile
    from datetime import date
    from unittest import mock

    from hydro_fetch.product import options
    from hydro_fetch.product.relation import stored_files
    from tests.delivery import products

    in_date = inputs["argv"][1]
    day = date.fromisoformat(in_date)
    folder = Path(inputs["prefix"])
    with tempfile.TemporaryDirectory() as home, _registry(home, options, products, mock):
        # The old list is read from empty files; a product of each stands in their place.
        for old in sorted(folder.glob("*.nc")):
            stamp = f"{old.name[:4]}-{old.name[4:6]}-{old.name[6:8]}"
            # A quality file has no record; it stays in the folder for the listing to leave out.
            if "qaqc" in old.name:
                continue
            old.unlink()
            products.source(old, times=[f"{stamp}T00:00:00"], rows={"rain": [1.0]}, features=None)
        found = stored_files(folder, days=(day, day))
    return {"in_date": np.array([in_date]), "file_list": np.array([f"<folder>/{path.name}" for path in found])}


@entry("_old_code_to_refactor/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py:36-45")
def _a1_units(inputs):
    import tempfile
    from unittest import mock

    from hydro_fetch.product import container, options
    from tests.delivery import products

    rain = inputs["new_ds"]["rainrate"]
    with tempfile.TemporaryDirectory() as home, _registry(home, options, products, mock):
        path = products.source(
            Path(home) / "monthly.nc",
            times=rain["time"].values,
            rows={"rain": rain.values},
            features=None,
            units=inputs["units"],
            quantity="rain",
            quantity_kind="amount",
            timestep="P1M",
            time_stamp_position="interval_start",
            datum=None,
            extent={"valid_time": ["2015-01-01T00:00:00Z", "2015-02-01T00:00:00Z"]},
        )
        with container.read_netcdf(path) as stored:
            return {"rain": stored["rain"].values, "units": np.array([stored["rain"].attrs["units"]])}
