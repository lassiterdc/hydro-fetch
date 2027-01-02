"""Containers and the logical payload digest."""

from __future__ import annotations

import json
import threading
import time
import warnings

import dask
import dask.array as da
import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.container import (
    ContainerError,
    open_artifact,
    payload_digest,
    write_netcdf,
    write_zarr,
)

FORMATS = {"netcdf": (write_netcdf, ".nc"), "zarr": (write_zarr, ".zarr")}


def dataset(values=None, units="mm", dtype="float32", scale=None, fill=None):
    data = xr.Dataset(
        {"rain": (("t", "x"), np.arange(12, dtype=dtype).reshape(3, 4) if values is None else values)},
        coords={
            "t": np.array(["2026-01-01", "2026-01-02", "2026-01-03"], dtype="datetime64[ns]"),
            "x": [1.0, 2.0, 3.0, 4.0],
            "name": ("x", np.array(["a", "bb", "c", "d"], dtype=object)),
        },
    )
    data["rain"].attrs["units"] = units
    if scale is not None:
        data["rain"].encoding.update(dtype="int16", scale_factor=scale, _FillValue=-9999)
    if fill is not None:
        data["rain"].encoding["_FillValue"] = fill
    return data


def digest_of(tmp_path, kind, name, data, record="{}", **options):
    write, suffix = FORMATS[kind]
    path = tmp_path / f"{name}{suffix}"
    write(data, path, fields={"source_list": record}, record=record, **options)
    return payload_digest(path)


@pytest.mark.parametrize("kind", FORMATS)
def test_digest_ignores_the_record_and_the_layout(tmp_path, kind):
    base = digest_of(tmp_path, kind, "base", dataset())
    assert digest_of(tmp_path, kind, "record", dataset(), record='{"other":1}') == base
    assert digest_of(tmp_path, kind, "plain", dataset(), compression={}) == base
    layout = {"netcdf": {"chunksizes": (1, 2)}, "zarr": {"chunks": (1, 2)}}[kind]
    path = tmp_path / ("layout" + FORMATS[kind][1])
    data = dataset()
    data["rain"].encoding.update(layout)
    if kind == "netcdf":
        data.to_netcdf(path, engine="netcdf4")
    else:
        data.to_zarr(path, zarr_format=3, consolidated=False)
    with open_artifact(path) as back:
        assert back["rain"].encoding.get("chunksizes", back["rain"].encoding.get("chunks")) == (1, 2)
    assert payload_digest(path) == base


@pytest.mark.parametrize("kind", FORMATS)
@pytest.mark.parametrize(
    "change",
    [
        {"values": np.arange(1, 13, dtype="float32").reshape(3, 4)},
        {"units": "in"},
        {"dtype": "float64"},
        {"fill": -1.0},
    ],
    ids=["value", "unit", "dtype", "fill"],
)
def test_digest_changes_with_the_payload(tmp_path, kind, change):
    assert digest_of(tmp_path, kind, "a", dataset()) != digest_of(tmp_path, kind, "b", dataset(**change))


@pytest.mark.parametrize("kind", FORMATS)
def test_digest_changes_with_a_scale_factor(tmp_path, kind):
    # The stored integers are identical; only the scale factor a reader applies differs.
    first = digest_of(tmp_path, kind, "a", dataset(scale=0.5))
    doubled = dataset(values=np.arange(12, dtype="float32").reshape(3, 4) * 2, scale=1.0)
    assert digest_of(tmp_path, kind, "b", doubled) != first


@pytest.mark.parametrize("kind", FORMATS)
def test_digest_is_the_same_in_small_blocks(tmp_path, kind, monkeypatch):
    base = digest_of(tmp_path, kind, "a", dataset())
    monkeypatch.setattr("hydro_fetch.product.container.BLOCK_BYTES", 1)
    assert payload_digest(tmp_path / ("a" + FORMATS[kind][1])) == base


@pytest.mark.parametrize("kind", FORMATS)
def test_rewriting_a_read_artifact_keeps_the_payload(tmp_path, kind):
    # Without the time axis: xarray respells a time unit string when it encodes decoded times again.
    base = digest_of(tmp_path, kind, "a", dataset(scale=0.5).drop_vars("t"))
    with open_artifact(tmp_path / ("a" + FORMATS[kind][1])) as back:
        assert digest_of(tmp_path, kind, "b", back, record='{"other":1}') == base


@pytest.mark.parametrize("kind", FORMATS)
def test_failures_carry_the_path(tmp_path, kind):
    write, suffix = FORMATS[kind]
    path = tmp_path / f"a{suffix}"
    write(dataset(), path, fields={}, record="{}")
    with pytest.raises(ContainerError) as existing:
        write(dataset(), path, fields={}, record="{}")
    assert existing.value.path == path
    missing = tmp_path / f"missing{suffix}"
    with pytest.raises(ContainerError) as absent:
        payload_digest(missing)
    assert absent.value.path == missing


def test_fixed_width_text_is_stored_in_zarr_as_string(tmp_path):
    data = xr.Dataset(
        {"name": ("x", np.array(["aa", "bb"], dtype="<U2"))},
        coords={"x": [0, 1]},
    )
    path = tmp_path / "text.zarr"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        write_zarr(data, path, fields={"source_list": '"[]"'}, record="{}")
    text = " ".join(str(item.message) for item in caught)
    assert "FixedLengthUTF32" not in text and "does not have a Zarr V3" not in text
    meta = json.loads((path / "name" / "zarr.json").read_text(encoding="utf-8"))
    assert meta["data_type"] == "string"
    with open_artifact(path) as back:
        assert list(back["name"].values) == ["aa", "bb"]


@pytest.mark.parametrize("kind", FORMATS)
def test_a_failed_write_has_no_thread_writing_after_it_raises(tmp_path, kind):
    running = []

    def block(index):
        running.append(index)
        try:
            if index == 0:
                raise ValueError("this block fails")
            time.sleep(0.05)
            return np.zeros((1, 4), dtype="float32")
        finally:
            running.remove(index)

    parts = [da.from_delayed(dask.delayed(block)(i), shape=(1, 4), dtype="float32") for i in range(12)]
    data = xr.Dataset({"rain": (("t", "x"), da.concatenate(parts))})
    write, suffix = FORMATS[kind]
    with dask.config.set(num_workers=4), pytest.raises(ContainerError, match="this block fails"):
        write(data, tmp_path / f"bad{suffix}", fields={}, record="{}")
    assert running == []


def test_a_chosen_scheduler_is_kept(tmp_path):
    threads = []

    def block():
        threads.append(threading.current_thread())
        return np.zeros((1, 4), dtype="float32")

    data = xr.Dataset({"rain": (("t", "x"), da.from_delayed(dask.delayed(block)(), shape=(1, 4), dtype="float32"))})
    with dask.config.set(scheduler="synchronous"):
        write_zarr(data, tmp_path / "a.zarr", fields={}, record="{}")
    assert threads == [threading.main_thread()]
