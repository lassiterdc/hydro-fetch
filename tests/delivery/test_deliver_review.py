"""Edge cases of the delivery entry point that the builder's tests leave open."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from hydro_fetch.delivery import DeliveryError
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options

from . import products

REQUEST = {
    "units": "m",
    "clock": "UTC",
    "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"],
    "use": "water_level",
    "vertical_datum": "NAVD88",
}


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """Point the option registry at a copy that registers a supported source dataset."""
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def _refused(tmp_path, source, match, **overrides):
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match=match):
        deliver(source, "swmm_time_series", target, {**REQUEST, **overrides}, run_context=products.RUN)
    assert not target.exists()


def test_an_offset_change_only_in_the_run_period_is_refused(tmp_path):
    # The product ends before the change of 2024-03-10 07:00 UTC; only the run goes past it.
    source = products.source(tmp_path / "source.nc", times=pd.date_range("2024-03-10 03:00", periods=3, freq="h"))
    _refused(
        tmp_path,
        source,
        "offset",
        clock="America/New_York",
        run_period=["2024-03-09 22:00", "2024-03-10 04:00"],
        missing_ends="hold",
    )


@pytest.mark.parametrize("start", ["0202-01-01 00:00", "1500-01-01 00:00"])
def test_a_run_period_outside_the_timestamp_range_is_a_delivery_refusal(tmp_path, start):
    source = products.source(tmp_path / "source.nc")
    _refused(tmp_path, source, "run_period", run_period=[start, "2024-01-01 02:00"])


@pytest.mark.parametrize("clock", ["-05:75", "+00:99"])
def test_an_offset_with_impossible_minutes_is_refused_as_a_clock(tmp_path, clock):
    source = products.source(tmp_path / "source.nc")
    _refused(tmp_path, source, "clock", clock=clock)


def test_a_time_step_stated_per_variable_is_delivered(tmp_path):
    per_variable: Any = {"water": "PT1H"}  # `emit` takes a fact per variable; the helper is typed for one value
    source = products.source(tmp_path / "source.nc", timestep=per_variable)
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, REQUEST, run_context=products.RUN)
    assert (target / "water@A.dat").is_file()
