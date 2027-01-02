"""Review checks of the shared parts: values that pass a one-sided comparison, and the two new types."""

from __future__ import annotations

import pickle

import pytest

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import RegistryError, load_registry

NAN = float("nan")


@pytest.mark.parametrize(
    ("changes", "where"),
    [({"x": (NAN, 1.0)}, "x"), ({"y": (0.0, NAN)}, "y"), ({"nx": NAN}, "nx"), ({"ny": NAN}, "ny")],
)
def test_a_grid_refuses_a_value_that_is_not_a_number(changes, where):
    fields = {"crs": "EPSG:4326", "x": (0.0, 1.0), "y": (0.0, 1.0), "nx": 1, "ny": 1, **changes}
    with pytest.raises(ConfigurationError) as refused:
        Grid(**fields)
    assert [problem.where for problem in refused.value.problems] == [where]


def test_a_dataset_without_a_quantity_is_refused_with_its_entry(tmp_path):
    path = tmp_path / "options.yaml"
    path.write_text(
        "decisions: {}\ndatasets:\n"
        "  z: {text: an entry of a test, state: supported, quantities: {}, classes: [grid], axes: [valid_time], arose: observed,\n"
        "      version: '1', first_day: '2024-01-01', grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 1, ny: 1}}\n"
        "shared:\n"
        "  value_version: '1'\n"
        "  libraries:\n"
        "    numpy: ['1']\n"
        "    xarray: ['1']\n"
        "    zarr: ['1']\n"
        "    netcdf4: ['1']\n"
        "    shapely: ['1']\n"
        "    rioxarray: ['1']\n"
        "    rasterio: ['1']\n"
        "    pandas: ['1']\n"
        "    pint: ['1']\n"
        "    geopandas: ['1']\n"
        "    eccodes: ['1']\n"
        "    eccodeslib: ['1']\n"
        "    pyproj: ['1']\n"
        "units: {rate: mm/h, amount: mm, level: m}\n",
        encoding="utf-8",
    )
    with pytest.raises(RegistryError, match="datasets.z.*quantities"):
        load_registry(path)


def test_a_configuration_error_survives_a_process_boundary():
    error = ConfigurationError([Problem("crs", "the coordinate system is empty", "")])
    received = pickle.loads(pickle.dumps(error))
    assert received.problems == error.problems
    assert str(received) == str(error)
