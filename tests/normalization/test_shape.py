"""The cells a shape keeps, against an exact overlap."""

import dask
import dask.array as da
import numpy as np
import pytest
import shapely
import xarray as xr
from shapely.geometry import MultiPolygon, Polygon, box

from hydro_fetch.acquisition.input import cut
from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.grid import centres
from hydro_fetch.normalization.shape import keep_touched
from hydro_fetch.product.grid import Grid

UNIT = Grid("EPSG:4326", (0, 6), (0, 5), 6, 5)
FINE = Grid("EPSG:4326", (-130, -60), (20, 55), 7000, 3500)


def window(grid, west=0, south=0, columns=None, rows=None):
    """Cells of `grid` from the column and the row, counted from the west and south."""
    x, y = centres(grid)
    columns, rows = columns or grid.nx, rows or grid.ny
    x, y = x[west : west + columns], y[grid.ny - south - rows : grid.ny - south]
    data = xr.DataArray(
        np.ones((1, y.size, x.size), dtype=np.float32),
        coords={"time": [0], "latitude": y, "longitude": x},
        dims=("time", "latitude", "longitude"),
    )
    return data.rio.set_spatial_dims("longitude", "latitude").rio.write_crs(grid.crs)


def kept(values, geometry, grid):
    out = keep_touched(values, geometry, grid)
    return np.isfinite(out.values[0])


def exact(values, geometry, grid):
    half_x = (grid.x[1] - grid.x[0]) / grid.nx / 2
    half_y = (grid.y[1] - grid.y[0]) / grid.ny / 2
    x, y = np.meshgrid(values["longitude"].values, values["latitude"].values)
    return shapely.area(shapely.intersection(geometry, shapely.box(x - half_x, y - half_y, x + half_x, y + half_y))) > 0


@pytest.mark.parametrize(
    "geometry",
    [
        Polygon([(1.2, 1.3), (4.7, 1.9), (2.1, 3.8)]),
        box(2.2, 2.2, 2.8, 2.8),
        Polygon([(2.40, 0.5), (2.41, 4.5), (2.4101, 0.5)]),
        Polygon([(0.5, 0.5), (5.5, 0.5), (5.5, 4.5), (0.5, 4.5)], [[(1.9, 1.5), (2.5, 1.5), (3.5, 2.5), (1.9, 2.5)]]),
        MultiPolygon([box(0.1, 0.1, 0.2, 0.2), box(4.9, 3.9, 5.1, 4.1)]),
        Polygon([(1.5, 3.5), (2.5, 3.5), (1.5, 2.5)]),
    ],
    ids=["slanted", "inside-one-cell", "narrow", "hole", "two-parts", "corner-triangle"],
)
def test_each_touched_cell_is_kept_and_no_other(geometry):
    values = window(UNIT)
    np.testing.assert_array_equal(kept(values, geometry, UNIT), exact(values, geometry, UNIT))


def test_a_cell_met_only_at_a_corner_is_left_out_and_one_with_its_centre_outside_is_kept():
    mask = kept(window(UNIT), Polygon([(1.5, 3.5), (2.5, 3.5), (1.5, 2.5)]), UNIT)
    # Rows count from the north: latitude 2.5 is row 2, longitude 2.5 is column 2.
    assert not mask[2, 2]
    # The centre (2.5, 3.5) lies on the corner of the triangle and outside its inside.
    assert mask[1, 2]


def test_a_slight_entry_is_kept_and_a_shared_edge_is_not():
    geometry = Polygon([(1.0, 1.2), (2.0001, 1.2), (2.0, 1.8), (1.0, 1.9)])
    mask = kept(window(UNIT), geometry, UNIT)
    assert mask[3, 1] and mask[3, 2]
    assert not mask[3, 0] and mask.sum() == 2


@pytest.mark.parametrize("grow", [0.0, 1e-9])
def test_a_rectangle_on_cell_edges_keeps_every_cell_of_cut(grow):
    rectangle = (-100.0, 30.0, -99.95, 30.04)
    rectangle = (rectangle[0] - grow, rectangle[1] - grow, rectangle[2] + grow, rectangle[3] + grow)
    values = window(FINE, west=2995, south=995, columns=15, rows=15)
    cells = cut(values, rectangle)
    assert kept(cells, box(*rectangle), FINE).all()
    assert cells.sizes["latitude"] == kept(cells, box(*rectangle), FINE).shape[0]


def test_a_window_of_one_cell_is_marked():
    assert kept(window(UNIT, west=2, south=2, columns=1, rows=1), box(2.2, 2.2, 2.3, 2.3), UNIT).all()


def test_a_shape_beside_the_grid_is_refused():
    with pytest.raises(ProcessingError, match="touches no cell"):
        keep_touched(window(UNIT), box(10, 10, 11, 11), UNIT)


def test_no_value_is_read():
    def fail():
        raise AssertionError("a value was read")

    values = window(UNIT)
    lazy = values.copy(data=da.from_delayed(dask.delayed(fail)(), shape=values.shape, dtype=np.float32))
    assert keep_touched(lazy, box(1.5, 1.5, 2.5, 2.5), UNIT).chunks is not None
