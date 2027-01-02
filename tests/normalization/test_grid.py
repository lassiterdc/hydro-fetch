"""The registered place of the cells."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.acquisition.input import cut
from hydro_fetch.normalization.grid import centres, match, signed
from hydro_fetch.normalization.readers import SourceFileError
from hydro_fetch.normalization.sources import describe
from hydro_fetch.product.options import load_registry


def source(dataset):
    """The description, the registered grid and coordinates as the files of the dataset state them."""
    description = describe(dataset)
    grid = load_registry().datasets[dataset].grid
    x = description.grid.x.first + description.grid.x.step * np.arange(grid.nx)
    y = description.grid.y.first + description.grid.y.step * np.arange(grid.ny)
    return description, grid, x, y


def stated(x, y):
    return xr.Dataset(coords={"latitude": y, "longitude": x})


@pytest.mark.parametrize("dataset", ["aorc", "mrms_v12"])
@pytest.mark.parametrize(
    ("change", "difference"),
    [
        (lambda x: x[1:], "columns, the registered grid has"),
        (lambda x: x[:-1], "columns, the registered grid has"),
        (lambda x: np.append(x, x[-1] + 0.01), "columns, the registered grid has"),
        (lambda x: x + 0.001, "longitude 0 is .* off by 0.001 degrees"),
    ],
    ids=["without-first", "without-last", "one-more", "moved"],
)
def test_a_grid_that_is_not_the_pattern_is_refused_with_file_and_difference(dataset, change, difference):
    description, grid, x, y = source(dataset)
    with pytest.raises(SourceFileError, match=f"the-file: .*{difference}"):
        match(stated(change(x), y), description, grid, "the-file")


def test_a_grid_as_aorc_writes_it_gets_the_registered_place():
    description, grid, x, y = source("aorc")
    found = match(stated(x, y), description, grid, "f")
    assert found.longitude.values[-1] == -60.0
    assert found.latitude.values[0] == 55.0 and found.latitude.values[-1] == 20.0
    # The cut of `acquisition` takes these coordinates as a registered grid.
    part = cut(found.rio.write_crs(grid.crs), (-80.0, 30.0, -79.99, 30.01))
    assert part.longitude.size == 2 and part.latitude.size == 2


def test_both_ways_to_count_longitudes_give_equal_coordinates():
    description, grid, x, y = source("mrms_v12")
    east = match(stated(x, y), description, grid, "f")
    west = match(stated(signed(x), y), description, grid, "f")
    np.testing.assert_array_equal(east.longitude.values, west.longitude.values)
    np.testing.assert_array_equal(east.longitude.values, centres(grid)[0])
    assert (np.diff(east.latitude.values) < 0).all()


def test_signed_longitudes_run_from_minus_180_to_180():
    np.testing.assert_array_equal(signed([0.0, 180.0, 230.0, 359.0, -90.0]), [0.0, 180.0, -130.0, -1.0, -90.0])
