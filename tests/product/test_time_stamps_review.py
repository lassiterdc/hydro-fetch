"""Review checks on the refusal of a variable without a valid value."""

from __future__ import annotations

import warnings

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.emit import EmitError

from .test_time_stamps import HOURLY, emit_product, registry  # noqa: F401  (autouse fixture)


def _grid(values, dtype, attrs):
    array = np.broadcast_to(np.array(values, dtype=dtype)[:, None, None], (len(HOURLY), 2, 3)).copy()
    return xr.Dataset(
        {"rain": (("time", "y", "x"), array, attrs)},
        coords={"time": HOURLY, "y": [0.0, 1.0], "x": [0.0, 1.0, 2.0]},
    )


@pytest.mark.parametrize(
    ("values", "dtype", "attrs"),
    [
        # A float32 marker stated as a Python float: the file casts it to float32.
        ([-9999.9] * 3, "f4", {"_FillValue": -9999.9}),
        # Packed values that were not decoded: the marker is in stored units.
        ([-9999] * 3, "i2", {"_FillValue": np.int16(-9999), "scale_factor": 0.1}),
    ],
    ids=["float32_marker", "packed_values"],
)
def test_a_variable_that_reads_back_all_missing_is_refused(tmp_path, values, dtype, attrs):
    with pytest.raises(EmitError, match="no valid value"):
        emit_product(tmp_path / "a.nc", data=_grid(values, dtype, attrs))


def test_several_missing_markers_leave_a_valid_variable_writable(tmp_path):
    data = _grid([1.0, -9999.0, -8888.0], "f8", {"missing_value": np.array([-9999.0, -8888.0])})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        path = emit_product(tmp_path / "a.nc", data=data)
    assert path.exists()
