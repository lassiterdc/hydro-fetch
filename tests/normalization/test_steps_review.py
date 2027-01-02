"""Writes and value checks that run beside each other."""

import gc
import os
import threading
import time

import dask
import dask.array as da
import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.container import ContainerError, write_netcdf, write_zarr
from hydro_fetch.product.schema import ValueWatch

WAIT = 10


def test_a_block_without_value_does_not_undo_one_with_a_value():
    variable = xr.DataArray(np.array([np.nan, 1.0], dtype=np.float32), dims="x").chunk({"x": 1})
    watch = ValueWatch(variable)
    valid = watch.valid
    empty_started = threading.Event()

    def ordered(block):
        # The block without a value starts first and ends last.
        if np.isnan(block).all():
            empty_started.set()
            deadline = time.monotonic() + WAIT
            while not watch.found and time.monotonic() < deadline:
                time.sleep(0.001)
        else:
            assert empty_started.wait(WAIT)
        return valid(block)

    watch.valid = ordered
    with dask.config.set(scheduler="threads", num_workers=2):
        watch.watched(variable.variable).compute()
    assert watch.holds()


def test_overlapping_writes_leave_the_dask_settings_as_they_were(tmp_path):
    first_inside, second_inside, first_done = threading.Event(), threading.Event(), threading.Event()
    failures = []

    def product(entered, leave):
        def block():
            entered.set()
            assert leave.wait(WAIT)
            return np.zeros(4, dtype=np.float32)

        values = da.from_delayed(dask.delayed(block)(), shape=(4,), dtype=np.float32)
        return xr.Dataset({"rain": ("x", values)})

    def write(name, data, done=None):
        try:
            write_zarr(data, tmp_path / name, fields={}, record="{}")
        except Exception as error:  # a thread cannot raise into the test
            failures.append(error)
        finally:
            if done is not None:
                done.set()

    before = dask.config.get("pool", None)
    first = threading.Thread(target=write, args=("a.zarr", product(first_inside, second_inside), first_done))
    second = threading.Thread(target=write, args=("b.zarr", product(second_inside, first_done)))
    try:
        first.start()
        assert first_inside.wait(WAIT)
        second.start()
        first.join(3 * WAIT)
        second.join(3 * WAIT)
        after = dask.config.get("pool", None)
    finally:
        dask.config.config.pop("pool", None)
    assert failures == []
    assert after is before


def open_files_under(folder):
    held = []
    for number in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{number}")
        except OSError:
            continue
        if target.startswith(str(folder)):
            held.append(target)
    return held


def test_a_failed_netcdf_write_closes_its_file(tmp_path):
    def block():
        raise ValueError("this block fails")

    values = da.from_delayed(dask.delayed(block)(), shape=(4,), dtype=np.float32)
    # Without the collector: the write itself has to close the file, not a later collection.
    gc.disable()
    try:
        with pytest.raises(ContainerError, match="this block fails"):
            write_netcdf(xr.Dataset({"rain": ("x", values)}), tmp_path / "a.nc", fields={}, record="{}")
        held = open_files_under(tmp_path.resolve())
    finally:
        gc.enable()
        gc.collect()
    assert held == []
