"""Codes, units, refusals and whole numbers."""

from types import SimpleNamespace

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.numbers import MOST_STEPS, whole
from hydro_fetch.normalization.values import clean
from hydro_fetch.product.container import read_netcdf, read_zarr, write_netcdf, write_zarr

AORC_STEP = 0.10000000149011612
RADAR = SimpleNamespace(codes={-3: "no coverage", -1: "missing"}, packed=None, to_registered=1)
TIMES = np.array(["2026-01-01T00", "2026-01-01T01"], dtype="datetime64[ns]")


def field(values, chunks=None):
    data = xr.DataArray(np.array(values, dtype=np.float64), dims=("time", "x"), coords={"time": TIMES[: len(values)]})
    return data if chunks is None else data.chunk(chunks)


def files(count=2):
    return xr.DataArray(np.array(["one.grib2", "two.grib2"][:count]), dims="time")


@pytest.mark.parametrize("chunks", [None, {"time": 1}])
def test_codes_become_missing_and_zero_stays_zero(chunks):
    out = clean(field([[-3, -1, 0, 2.5], [1e6, 0, 0, 0]], chunks), files(), RADAR, "rate")
    assert out.dtype == np.float32
    np.testing.assert_array_equal(out.values, [[np.nan, np.nan, 0, 2.5], [1e6, 0, 0, 0]])


def test_packed_and_converted_values_are_rounded_once():
    stated = SimpleNamespace(codes={-32767: "missing"}, packed=AORC_STEP, to_registered=0.3048)
    out = clean(field([[-32767, 7]]), files(1), stated, "amount")
    assert out.values[0, 1] == np.float32(7 * AORC_STEP * 0.3048)
    assert np.isnan(out.values[0, 0])


@pytest.mark.parametrize("chunks", [None, {"time": 1}])
@pytest.mark.parametrize(
    ("bad", "message"),
    [(-2.0, "value -2.0 is below zero"), (np.inf, "value inf is infinite"), (np.nan, "value nan is not a number")],
)
def test_a_value_no_source_can_hold_is_refused(chunks, bad, message):
    data = field([[0, 0, 0], [bad, 0, bad]], chunks)
    with pytest.raises(ProcessingError, match=rf"two.grib2: at 2026-01-01T01:00:00 the {message}.* 2 cell"):
        clean(data, files(), RADAR, "rate").compute()


def test_a_negative_level_is_kept():
    level = SimpleNamespace(codes={}, packed=None, to_registered=0.3048)
    assert clean(field([[-2.0]]), files(1), level, "level").values[0, 0] == np.float32(-2.0 * 0.3048)


@pytest.mark.parametrize("step", [0.1, AORC_STEP])
@pytest.mark.parametrize(
    ("write", "read", "name"), [(write_zarr, read_zarr, "a.zarr"), (write_netcdf, read_netcdf, "a.nc")]
)
def test_stored_values_read_back_equal_at_32_bits(tmp_path, step, write, read, name):
    counts = np.array([0, 1, 3, 12345, MOST_STEPS - 1, MOST_STEPS])
    values = (counts * step).astype(np.float32)
    data = xr.DataArray(np.append(values, np.float32(np.nan))[None], dims=("time", "x"), coords={"time": TIMES[:1]})
    stored = whole(data, files(1), step)
    assert stored.dtype == np.int32
    write(stored.to_dataset(name="rain"), tmp_path / name, fields={}, record="{}")
    with read(tmp_path / name) as back:
        np.testing.assert_array_equal(back["rain"].values.astype(np.float32), data.values)


@pytest.mark.parametrize(
    ("value", "message"), [((MOST_STEPS + 1) * 0.1, "more than 8388608 steps"), (0.15, "no whole number of steps")]
)
def test_a_value_off_the_step_or_too_large_is_refused(value, message):
    data = field([[value]]).astype(np.float32)
    with pytest.raises(ProcessingError, match=rf"one.grib2: at 2026-01-01T00:00:00 .*{message}"):
        whole(data, files(1), 0.1)


def test_without_a_step_the_values_stay_decimal():
    data = field([[0.15, np.nan]]).astype(np.float32)
    assert whole(data, files(1), None) is data
