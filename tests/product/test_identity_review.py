"""Review probes: coverage is judged on what the artifact holds, and writing leaves the input alone."""

from __future__ import annotations

import pytest
import xarray as xr
from shapely.geometry import box

from hydro_fetch.product.container import write_netcdf, write_zarr
from hydro_fetch.product.identity import Identity, MethodStep, Parent, SourceEntry, derive

LONG = ["2000-01-01", "2020-01-01"]
SHORT = ["2010-01-01", "2020-01-01"]


def parents_of_one_dataset():
    source = SourceEntry("aorc", "1.1", "observed")
    return [
        Parent(Identity.from_source(source, ["rain"]), {"valid_time": LONG}),
        Parent(Identity.from_source(source, ["temp"]), {"valid_time": SHORT}),
    ]


def test_variables_trimmed_to_their_common_span_need_no_ranges():
    identity = derive(parents_of_one_dataset(), variables=["rain", "temp"], extent={"valid_time": SHORT})
    (source,) = identity.sources
    assert source.final is not None
    assert source.final.variables == ("rain", "temp")
    assert not source.final.ranges


def test_a_derived_variable_does_not_inherit_the_parents_coverage_refusal():
    step = MethodStep("evaporation", "hargreaves", produces=("pet",))
    identity = derive(parents_of_one_dataset(), [step], variables=["pet"], extent={"valid_time": SHORT})
    assert [entry.final.variables for entry in identity.entries if entry.final] == [("pet",)]


@pytest.mark.parametrize(("write", "name"), [(write_netcdf, "a.nc"), (write_zarr, "a.zarr")])
def test_writing_leaves_the_callers_encoding_alone(tmp_path, write, name):
    data = xr.Dataset({"rain": ("t", [0.0, 1.0])})
    data["rain"].encoding = {"dtype": "float32", "least_significant_digit": 3}
    write(data, tmp_path / name, fields={}, record="{}")
    assert data["rain"].encoding == {"dtype": "float32", "least_significant_digit": 3}


def test_variables_split_differently_across_parents_but_both_complete_need_no_ranges():
    source = SourceEntry("aorc", "1.1", "observed")
    spans = [("rain", ["2000-01-01", "2010-01-01"]), ("rain", SHORT), ("temp", LONG)]
    parents = [Parent(Identity.from_source(source, [name]), {"valid_time": span}) for name, span in spans]
    identity = derive(parents, variables=["rain", "temp"], extent={"valid_time": LONG})
    (entry,) = identity.sources
    assert entry.final is not None
    assert entry.final.variables == ("rain", "temp")
    assert not entry.final.ranges


def test_area_tiles_covering_what_another_parent_covers_whole_need_no_ranges():
    source = SourceEntry("aorc", "1.1", "observed")

    def area(west, east):
        return {"crs": "EPSG:4326", "geometry": box(west, 0, east, 1)}

    tiles = [("rain", area(0, 1)), ("rain", area(1, 2)), ("temp", area(0, 2))]
    parents = [Parent(Identity.from_source(source, [name]), {"horizontal": tile}) for name, tile in tiles]
    identity = derive(parents, variables=["rain", "temp"], extent={"horizontal": area(0, 2)})
    (entry,) = identity.sources
    assert entry.final is not None
    assert entry.final.variables == ("rain", "temp")
    assert not entry.final.ranges
