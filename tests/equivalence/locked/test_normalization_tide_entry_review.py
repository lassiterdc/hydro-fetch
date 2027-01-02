"""Reviewer's tests of the tide gage comparison and of what its entry leaves unasserted."""

from __future__ import annotations

import types
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization import normalize
from hydro_fetch.normalization.readers import tide_gage
from hydro_fetch.normalization.sources import describe
from hydro_fetch.normalization.times import expected

ROOT = Path(__file__).resolve().parents[3]
ITEM = "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273"


def _frame(times: list[str], values: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"v": values}, index=pd.DatetimeIndex([f"2020-01-01T{time}" for time in times]))


def _inputs() -> dict:
    """The inputs of the old `duplicates` case."""
    level_times = ["00:00", "00:00", "00:06", "00:12"]
    return {
        "lst_dfs_wl": [_frame(level_times, [3.0, 9.0, np.nan, 5.0])],
        "lst_dfs_tide_pred": [_frame(level_times, [1.0, 7.0, 2.0, 1.0])],
        "lst_dfs_hourly_height": [_frame(["00:12", "01:00"], [4.0, 6.0])],
        "sta": types.SimpleNamespace(metadata={"name": "Sewells Point", "lat": 36.9467, "lng": -76.3308}),
    }


def test_the_entry_fails_when_conflicting_readings_are_taken(monkeypatch):
    """The refusal the entry asserts is a real check: a reader that keeps the first reading fails it."""
    monkeypatch.setattr(tide_gage, "join", lambda data: (data.drop_duplicates("time"), None))

    with pytest.raises(AssertionError, match="two readings"):
        red.new_side(ITEM, ROOT)(_inputs())


def test_the_entry_meets_the_refusal_of_an_hourly_level_off_the_hour(monkeypatch):
    """A product of `PT1H` refuses 05:12 UTC, so the entry has to assert that refusal.

    The old code kept the level of that time, and the comparison counts it as equal.
    """
    step = describe("tide_gage_level_1hr").timestep
    hourly = expected((date(2020, 1, 1), date(2020, 1, 1)), step, "instantaneous")
    assert np.datetime64("2020-01-01T05:12", "ns") not in hourly

    refusals = []
    prepare = normalize.prepare

    def watched(*args, **kwargs):
        try:
            return prepare(*args, **kwargs)
        except ProcessingError as error:
            refusals.append(str(error))
            raise

    # The table is loaded again by each lookup, so it takes the watched function.
    monkeypatch.setattr(normalize, "prepare", watched)
    red.new_side(ITEM, ROOT)(_inputs())

    assert any("not a time stamp" in message for message in refusals), refusals
