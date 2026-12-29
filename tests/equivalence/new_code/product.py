"""Table of new code for the product system (DR-10).

The compression setting and the container writers already exist in
``hydro_fetch.product.container``, so those entries are marked ``retrofit=True``. The other three
product rows wait for new code.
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
