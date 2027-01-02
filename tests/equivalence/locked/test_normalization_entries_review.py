"""Reviewer's tests of the rainfall comparisons and of what their entries leave unasserted."""

from __future__ import annotations

import tomllib
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import method_pairs
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.grid import centres, match
from hydro_fetch.normalization.readers import SourceFileError
from hydro_fetch.normalization.readers.grib2 import name_time
from hydro_fetch.normalization.sources import describe
from hydro_fetch.product.options import load_registry

ROOT = Path(__file__).resolve().parents[3]
DAY_RULES = "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:429-651"

# Each pair of the rainfall ranges and the function that carries its marker.
PAIRS = {
    "mrms-utc-stamps": "normalize:_stated_fields",
    "mrms-utc-tables": "normalize:_stated_fields",
    "mrms-joined-files": "normalize:prepare",
    "mrms-helper-coordinates": "normalize:prepare",
    "mrms-day-rules": "normalize:prepare",
    "mrms-signed-longitudes": "grid:signed",
    "mrms-registered-places": "grid:match",
    "mrms-combined-day": "grid:match",
    "mrms-gage-reference-grid": "grid:match",
    "mrms-grid-corners": "grid:centres",
    "mrms-file-longitudes": "sources:describe",
    "mrms-day-files": "readers.grib2:read",
    "mrms-name-time": "readers.grib2:name_time",
}


def test_every_rainfall_pair_is_listed_and_measured():
    """The thirteen pairs stand in the committed list and the ledger, and no row is unmeasured."""
    listed = {pair.pair_id: pair.current for pair in method_pairs.load_pairs()}
    ledger = tomllib.loads((ROOT / "src/hydro_fetch/equivalence/divergence_ledger.toml").read_text(encoding="utf-8"))

    for pair_id, function in PAIRS.items():
        assert listed.get(pair_id) == f"hydro_fetch.normalization.{function}", pair_id
        measured = [row["measured_consequence"] for row in ledger["row"] if row["pair_id"] == pair_id]
        assert measured, pair_id
        assert all(text.strip() and "unmeasured" not in text for text in measured), pair_id


def test_a_file_with_every_row_and_one_repeated_is_refused():
    """The gage entry's files also lack rows; here the repeated latitude is the only fault."""
    description = describe("mrms_v12")
    grid = load_registry().datasets[description.dataset].grid
    x, y = centres(grid)
    longitude = x % 360
    latitude = y.copy()
    match(xr.Dataset(coords={"latitude": latitude, "longitude": longitude}), description, grid, "whole")

    latitude[1] = latitude[0]
    with pytest.raises(SourceFileError):
        match(xr.Dataset(coords={"latitude": latitude, "longitude": longitude}), description, grid, "repeated")


def _day_rules(first_values):
    """Run the registered day rules on two made-up times of two cells."""
    held = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), np.array([[first_values], [[1e4, 0.0]]]))},
        coords={
            "time": np.array(["2020-01-01T00:00", "2020-01-01T00:02"], dtype="datetime64[ns]"),
            "latitude": [35.0],
            "longitude": [-80.0, -79.0],
        },
        attrs={"time_units": "proceeding", "rainrate_units": "mm_per_hour"},
    )
    inputs = {"ds_comb": held, "v_lats_most_recent": held["latitude"], "v_lons_most_recent": held["longitude"]}
    return red.new_side(DAY_RULES, ROOT)(inputs)


def test_the_day_rules_keep_rain_from_9000_and_read_a_code_as_missing():
    """The ruled limit itself is kept, on inputs that no stored case holds."""
    rain = _day_rules([9000.0, -3.0])["rainrate"]

    assert rain.shape == (720, 1, 2)
    np.testing.assert_array_equal(rain[:2, 0], [[9000.0, np.nan], [1e4, 0.0]])
    assert np.isnan(rain[2:]).all()


def test_the_day_rules_refuse_a_negative_value_that_is_no_code():
    """The old rules made every negative value missing; the new ones name it and stop."""
    with pytest.raises(ProcessingError, match="below zero"):
        _day_rules([0.0, -0.5])


@pytest.mark.parametrize("name", ["MRMS_20200101.grib2.gz", "no_time.grib2.gz", "x_20201301-000000.grib2.gz"])
def test_a_name_without_a_readable_time_states_none(name):
    assert name_time(name, describe("mrms_v12").name_time) is None
