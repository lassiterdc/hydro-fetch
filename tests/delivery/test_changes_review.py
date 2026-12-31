"""Reviewer's edge cases for the delivery changes."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery.changes import DeliveryError, apply


def _data(name: str) -> xr.Dataset:
    times = pd.date_range("2024-01-01", periods=1).to_numpy()
    return xr.Dataset({name: (("time", "feature"), np.array([[1.0]]))}, coords={"time": times, "feature": ["a"]})


def test_shorten_keeps_a_cut_name_off_the_feature_dimension():
    # 9 bytes; the 8-byte room cuts before the 2-byte character and leaves the dimension's name.
    changed, step = apply(_data("featureé"), "delivery_names", "shorten")
    (short,) = map(str, changed.data_vars)
    assert short != "feature"
    assert step.settings["columns"] == {short: "featureé"}


def test_clock_refuses_the_clock_of_the_machine():
    # Neither a zone name nor an offset: the recorded value would mean something else on each host.
    with pytest.raises(DeliveryError):
        apply(_data("water"), "delivery_clock", "zone", {"clock": "tzlocal()"})
