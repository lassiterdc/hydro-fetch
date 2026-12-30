"""Physical declarations: refusals, not-applicable values and missing data."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.container import read_netcdf, read_zarr, write_netcdf, write_zarr
from hydro_fetch.product.schema import SchemaError, declare

FACTS = {
    "quantity_kind": "amount",
    "timestep": "PT2M",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "instantaneous",
}
FORMATS = [(write_netcdf, read_netcdf, "a.nc"), (write_zarr, read_zarr, "a.zarr")]


def dataset():
    return xr.Dataset({"rain": ("t", np.array([0.0, np.nan, 2.0]), {"units": "mm"})})


@pytest.mark.parametrize("missing", ["timestep", "timezone", "crs", "time_stamp_position"])
def test_a_missing_required_fact_is_refused(missing):
    facts = {key: value for key, value in FACTS.items() if key != missing}
    with pytest.raises(SchemaError, match=missing):
        declare(dataset(), "grid", facts)


def test_units_are_required_of_each_variable():
    data = dataset().assign(temp=("t", np.zeros(3)))
    with pytest.raises(SchemaError, match="temp"):
        declare(data, "grid", FACTS)
    data["temp"].attrs["units"] = "K"
    assert declare(data, "grid", FACTS)["units"] == '{"rain":"mm","temp":"K"}'


@pytest.mark.parametrize(("write", "read", "name"), FORMATS)
def test_a_not_applicable_fact_is_written_as_such(tmp_path, write, read, name):
    fields = declare(dataset(), "grid", FACTS)
    write(dataset(), tmp_path / name, fields=fields, record="{}")
    with read(tmp_path / name) as back:
        assert back["hf_datum"].values.item() == '"not applicable"'
        assert back["hf_crs"].values.item() == '"EPSG:4326"'


def test_a_value_for_a_not_applicable_fact_is_refused():
    with pytest.raises(SchemaError, match="datum"):
        declare(dataset(), "grid", {**FACTS, "datum": "NAVD88"})


def test_an_unstated_optional_fact_is_left_out():
    assert "datum" not in declare(dataset(), "time_series", FACTS)
    assert declare(dataset(), "time_series", {**FACTS, "datum": "NAVD88"})["datum"] == '"NAVD88"'


def test_unknown_class_and_field_are_refused():
    with pytest.raises(SchemaError):
        declare(dataset(), "track", FACTS)
    with pytest.raises(SchemaError):
        declare(dataset(), "grid", {**FACTS, "colour": "blue"})


def test_an_integer_variable_without_a_missing_marker_is_refused():
    data = xr.Dataset({"count": ("t", np.array([0, 1]), {"units": "1"})})
    with pytest.raises(SchemaError, match="count"):
        declare(data, "grid", FACTS)
    data["count"].encoding["_FillValue"] = 0
    with pytest.raises(SchemaError, match="count"):
        declare(data, "grid", FACTS)
    data["count"].encoding["_FillValue"] = -1
    declare(data, "grid", FACTS)


def test_packing_floats_to_integers_needs_a_missing_marker():
    data = dataset()
    data["rain"].encoding.update(dtype="int16", scale_factor=0.1)
    with pytest.raises(SchemaError, match="rain"):
        declare(data, "grid", FACTS)


@pytest.mark.parametrize(("write", "read", "name"), FORMATS)
@pytest.mark.parametrize("packing", [{}, {"dtype": "int16", "scale_factor": 0.1, "_FillValue": -9999}])
def test_missing_data_reads_back_distinct_from_zero(tmp_path, write, read, name, packing):
    data = dataset()
    data["rain"].encoding.update(packing)
    write(data, tmp_path / name, fields=declare(data, "grid", FACTS), record="{}")
    with read(tmp_path / name) as back:
        values = back["rain"].values
    assert values[0] == 0.0
    assert np.isnan(values[1])
    assert values[2] == pytest.approx(2.0)
