"""Reviewer tests of the entry that writes."""

from __future__ import annotations

import json

import numpy as np
import pytest

from hydro_fetch.product.container import open_artifact
from hydro_fetch.resampling.aggregate import aggregate
from tests.resampling.products import RUN, day, product, reading_of, register, requested, stamps


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    register(tmp_path_factory.mktemp("registry"), monkeypatch)


def test_the_extent_of_readings_given_a_period_is_the_one_they_hold(tmp_path):
    # Readings from 06:00 to 11:00 of the first of two wanted days.
    times = stamps("2026-01-01T06:00", "2026-01-01T12:00", 60)
    parent = product(tmp_path / "spot.nc", "sensor", times, np.ones((6, 1, 1)), "PT1H", position="instantaneous")
    days = (day(1), day(2))
    out = aggregate(
        [parent],
        [reading_of("from_stamp")],
        tmp_path / "period.nc",
        format="netcdf",
        days=days,
        requested_extent=requested(days),
        lost_days={},
        run_context=RUN,
        memory=8000,
    )
    with open_artifact(out) as data:
        span = json.loads(data["hf_retrieved_span"].values.item())["valid_time"]
    assert span == ["2026-01-01T06:00:00Z", "2026-01-01T11:00:00Z"]
