import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.container import write_netcdf
from hydro_fetch.product.projection import read_parent
from hydro_fetch.product.record import Retrieval, build_record


def test_a_bare_parent_with_time_units_xarray_cannot_decode_is_read_as_incomplete(tmp_path):
    path = tmp_path / "monthly.nc"
    time = ("time", np.arange(3), {"units": "months since 1900-01-01"})
    xr.Dataset({"rain": ("time", np.arange(3.0))}, coords={"time": time}).to_netcdf(path)
    parent = read_parent(path)
    assert parent.document is None
    assert not parent.chain_complete


@pytest.mark.parametrize("fmt", ["NETCDF4_CLASSIC", "NETCDF3_64BIT"])
def test_the_in_band_record_is_read_from_a_classic_netcdf_conversion(tmp_path, fmt):
    names = (
        "source_list",
        "step_list",
        "requested_span",
        "retrieved_span",
        "code_identity",
        "config_identity",
        "value_versions",
        "source_files",
        "lost_days",
        "product_class",
    )
    fields = {name: canonical_json(name) for name in names}
    retrieval = Retrieval(
        "https://example.org/unit",
        "2020-01-05T00:00:00Z",
        10,
        "0" * 64,
        "gauges",
        "unit.grib",
        ("2020-01-01", "2020-01-01"),
        "coverage of the gauges",
        "mark-1",
    )
    record = build_record("a.nc", fields=fields, inputs=(retrieval,))
    native, converted = tmp_path / "a.nc", tmp_path / "converted.nc"
    data = xr.Dataset({"rain": ("t", np.arange(3.0))})
    write_netcdf(data, native, fields=record.fields, record=record.in_band())
    with xr.open_dataset(native) as stored:
        stored.to_netcdf(converted, format=fmt)
    assert read_parent(converted).chain_complete
