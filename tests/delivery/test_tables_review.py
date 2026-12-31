"""Review tests of the CSV and JSON table forms: what is written is what is read back."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from hydro_fetch.delivery import tables
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options

from . import products

FORMATS = ["csv", "json"]


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def round_trip(tmp_path, form, **kwargs):
    source = products.source(tmp_path / "source.nc", **kwargs)
    target = tmp_path / f"out.{form}"
    deliver(source, form, target, {"units": "m", "clock": "UTC"}, run_context=products.RUN)
    return (tables.read_csv if form == "csv" else tables.read_json)(target)


@pytest.mark.parametrize("form", FORMATS)
def test_every_double_reads_back_bit_for_bit(tmp_path, form):
    water = np.random.default_rng(0).uniform(-10, 10, (500, 1))
    times = pd.date_range("2024-01-01", periods=len(water), freq="h")
    back = round_trip(tmp_path, form, rows={"water": water}, times=times)
    assert np.array_equal(back["water"].values, water)


@pytest.mark.parametrize("form", FORMATS)
def test_stamps_with_and_without_a_fraction_of_a_second_read_back(tmp_path, form):
    times = pd.to_datetime(["2024-01-01 00:00:00", "2024-01-01 00:00:00.5", "2024-01-01 00:00:01"], format="ISO8601")
    back = round_trip(tmp_path, form, times=times, timestep="PT0.5S")
    assert list(back.indexes["time"]) == list(times)
