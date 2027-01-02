"""The ground a shape shares with the cells of a grid."""

from __future__ import annotations

import numpy as np
import pytest
import shapely
from pyproj import Geod, Transformer
from shapely.geometry import MultiPolygon, Polygon, box

from hydro_fetch.product.grid import Grid
from hydro_fetch.reduction.ground import ground, whole_ground

_MRMS = Grid("EPSG:4326", (-130.0, -60.0), (20.0, 55.0), 7000, 3500)
_GLOBE = Grid("EPSG:4326", (-180.0, 180.0), (-90.0, 90.0), 720, 360)
_POLAR = Grid("EPSG:3413", (-200_000.0, 200_000.0), (-200_000.0, 200_000.0), 100, 100)
_SOUTH_POLAR = Grid("EPSG:3031", (-200_000.0, 200_000.0), (-200_000.0, 200_000.0), 100, 100)
_UTM = Grid("EPSG:32617", (400_000.0, 420_000.0), (4_070_000.0, 4_090_000.0), 20, 20)
_LL = "EPSG:4326"


def _weights(shape, grid, crs=_LL) -> dict[tuple[int, int], float]:
    found = ground(shape, crs, grid)
    return {
        (int(c), int(r)): float(p / found.whole) for c, r, p in zip(found.columns, found.rows, found.parts, strict=True)
    }


def _same(first: dict, second: dict, tolerance: float = 1e-9) -> None:
    assert first.keys() == second.keys()
    assert [first[key] for key in first] == pytest.approx([second[key] for key in first], abs=tolerance)


def test_the_ground_is_that_of_the_ellipsoid():
    found = ground(box(10.0, 60.0, 11.0, 61.0), _LL, Grid(_LL, (10.0, 11.0), (60.0, 61.0), 1, 1))
    # The geodesic area of the same ring, with corners close enough to follow the parallels.
    ring = shapely.segmentize(box(10.0, 60.0, 11.0, 61.0), 0.001)
    geodesic = abs(Geod(ellps="WGS84").geometry_area_perimeter(ring)[0])
    assert found.whole == pytest.approx(geodesic, rel=1e-8)
    assert found.cells[0] == pytest.approx(found.whole, rel=1e-12)
    assert found.inside.tolist() == [True]


@pytest.mark.parametrize(("east", "total"), [(-60.01, 1.0), (-59.99, 0.75)], ids=["on-the-grid", "a-quarter-beyond"])
def test_the_weights_of_an_area_add_up_to_its_share_of_the_grid(east: float, total: float):
    shape = box(east - 0.04, 30.0, east, 30.03) if total == 1.0 else box(-60.03, 30.0, -59.99, 30.03)
    assert sum(_weights(shape, _MRMS).values()) == pytest.approx(total, abs=1e-9)


def test_rain_on_the_north_of_one_cell_and_the_south_of_the_next():
    grid = Grid(_LL, (0.0, 2.0), (60.0, 61.0), 2, 1)
    found = ground(MultiPolygon([box(0.0, 60.0, 1.0, 60.5), box(1.0, 60.5, 2.0, 61.0)]), _LL, grid)
    mean = float((found.parts * np.array([0.0, 10.0])).sum() / found.parts.sum())
    assert mean == pytest.approx(4.961690646, abs=1e-8)


def test_a_small_area_a_cell_without_a_centre_inside_and_a_touched_border():
    assert _weights(box(-99.999, 30.001, -99.992, 30.008), _MRMS) == {(3000, 1000): pytest.approx(1.0)}
    # Four corners of cells, without the centre of any.
    assert len(_weights(box(-99.992, 30.008, -99.988, 30.012), _MRMS)) == 4
    # The shape ends on the border of the next cell.
    assert list(_weights(box(-99.999, 30.001, -99.99, 30.008), _MRMS)) == [(3000, 1000)]


def test_nothing_special_happens_at_180_degrees():
    grid = Grid(_LL, (-180.25, 179.75), (0.0, 30.0), 720, 60)
    across = _weights(box(179.8, 10.1, 180.2, 10.4), grid)
    shifted = _weights(box(99.8, 10.1, 100.2, 10.4), grid)
    assert sorted(across) == [(0, 20)]
    assert list(shifted.values()) == pytest.approx(list(across.values()), abs=1e-9)
    assert not set(across) & set(_weights(box(-0.2, 10.1, 0.2, 10.4), grid))


def test_every_form_of_the_longitudes_gives_the_same_map():
    plain = _weights(box(179.6, 10.1, 180.3, 10.4), _GLOBE)
    assert sorted(column for column, _ in plain) == [0, 719]
    _same(plain, _weights(box(-180.4, 10.1, -179.7, 10.4), _GLOBE))
    _same(plain, _weights(MultiPolygon([box(179.6, 10.1, 180.0, 10.4), box(-180.0, 10.1, -179.7, 10.4)]), _GLOBE))
    assert sum(plain.values()) == pytest.approx(1.0, abs=1e-9)


def test_further_corners_on_a_long_edge_change_nothing():
    grid = Grid(_LL, (-180.0, 180.0), (0.0, 30.0), 72, 6)
    one = Polygon([(-100, 10), (0, 10), (100, 10), (100, 20), (0, 20), (-100, 20)])
    three = Polygon(
        [(-100, 10), (-30, 10), (0, 10), (70, 10), (100, 10), (100, 20), (70, 20), (0, 20), (-30, 20), (-100, 20)]
    )
    first = _weights(one, grid)
    _same(first, _weights(three, grid))
    found = ground(one, _LL, grid)
    # The cell at Greenwich lies wholly inside.
    assert found.inside[(found.columns == 36) & (found.rows == 2)].tolist() == [True]


@pytest.mark.parametrize("step_limit", [1e-7], ids=["projected-file"])
def test_a_feature_in_a_map_projection_gives_the_map_of_the_same_feature_in_degrees(step_limit: float):
    shape = box(-77.99, 36.81, -77.96, 36.84)
    forward = Transformer.from_crs(_LL, "EPSG:32618", always_xy=True)
    projected = shapely.transform(
        shapely.segmentize(shape, 0.0005), lambda c: np.column_stack(forward.transform(c[:, 0], c[:, 1]))
    )
    _same(_weights(shape, _MRMS), _weights(projected, _MRMS, "EPSG:32618"), step_limit)


def test_a_projected_grid_and_a_shape_of_its_own_system():
    own = box(405_250.0, 4_075_500.0, 407_750.0, 4_076_500.0)
    found = _weights(own, _UTM, "EPSG:32617")
    assert sorted(found) == [(5, 5), (5, 6), (6, 5), (6, 6), (7, 5), (7, 6)]
    # The projection keeps no areas, so the shares differ from those of the plane only a little.
    assert found[(5, 5)] == pytest.approx(0.75 * 0.5 / 2.5, abs=1e-4)
    assert sum(found.values()) == pytest.approx(1.0, abs=1e-9)


def test_the_steps_along_an_edge_are_short_enough():
    triangle = Polygon([(-99.99, 30.0), (-99.96, 30.0), (-99.975, 30.027)])
    found = _weights(triangle, _MRMS)
    finer = _weights(shapely.segmentize(triangle, 0.00001), _MRMS)
    # Corners every 0.001 degrees, a tenth of the side of a cell.
    _same(found, finer, 2e-8)


def test_a_projected_grid_across_180_degrees():
    grid = Grid("EPSG:3832", (3_330_000.0, 3_350_000.0), (990_000.0, 1_010_000.0), 20, 20)
    found = _weights(box(179.95, 8.95, 180.05, 9.05), grid)
    assert sum(found.values()) == pytest.approx(1.0, abs=1e-8)


@pytest.mark.parametrize(("grid", "crs"), [(_POLAR, "EPSG:3413"), (_SOUTH_POLAR, "EPSG:3031")], ids=["north", "south"])
@pytest.mark.parametrize(
    "bounds",
    [(-9_000.0, -7_000.0, 11_000.0, 13_000.0), (500.0, 500.0, 1_500.0, 1_500.0), (5_000.0, 3_000.0, 9_000.0, 8_000.0)],
    ids=["around-the-pole", "inside-the-cell-of-the-pole", "beside-the-pole"],
)
def test_a_box_at_a_pole(grid: Grid, crs: str, bounds):
    found = _weights(box(*bounds), grid, crs)
    assert sum(found.values()) == pytest.approx(1.0, abs=1e-9)


def _cap(latitude: float) -> Polygon:
    longitudes = np.arange(-180.0, 181.0, 45.0)
    return Polygon([(lon, latitude) for lon in longitudes] + [(lon, 90.0) for lon in longitudes[::-1]])


def test_a_cap_written_in_degrees_and_a_ring_around_the_pole():
    cap = ground(_cap(89.5), _LL, _POLAR)
    assert cap.parts.sum() / cap.whole == pytest.approx(1.0, abs=1e-9)
    # The closed formula of a cap of the ellipsoid, as the geodesic area of its parallel.
    ring = [(lon, 89.5) for lon in np.arange(-180.0, 180.0, 0.01)]
    geodesic = abs(Geod(ellps="WGS84").polygon_area_perimeter(*zip(*ring, strict=True))[0])
    assert cap.whole == pytest.approx(geodesic, rel=1e-4)
    annulus = _cap(89.0).difference(_cap(89.7))
    assert (49, 49) not in _weights(annulus, _POLAR)
    assert sum(_weights(annulus, _POLAR).values()) == pytest.approx(1.0, abs=1e-9)


def test_a_feature_from_pole_to_pole():
    shape = Polygon([(-100, -90), (0, -90), (100, -90), (100, 90), (0, 90), (-100, 90)])
    found = ground(shape, _LL, Grid(_LL, (-180.0, 180.0), (-90.0, 90.0), 36, 18))
    assert found.parts.sum() / found.whole == pytest.approx(1.0, abs=1e-12)


def test_a_feature_from_pole_to_pole_on_a_projected_grid_has_the_ground_it_has_in_degrees():
    shape = box(-100.0, -90.0, -70.0, 90.0)
    grid = Grid("EPSG:32617", (400_000.0, 420_000.0), (4_070_000.0, 4_090_000.0), 20, 20)
    expected = ground(shape, _LL, Grid(_LL, (-180.0, 180.0), (-90.0, 90.0), 36, 18)).whole
    # The edges are straight in the projection between corners, so the two differ a little.
    assert ground(shape, _LL, grid).whole == pytest.approx(expected, rel=1e-4)


def test_the_whole_of_an_area_beyond_the_grid_is_its_ground():
    shape = box(10.0, 10.0, 10.5, 10.5)
    assert ground(shape, _LL, _MRMS).columns.size == 0
    assert whole_ground(shape, _LL, _MRMS) == pytest.approx(ground(shape, _LL, _GLOBE).whole, rel=1e-9)


def test_a_map_of_a_part_of_the_grid_has_the_parts_of_the_whole_grid():
    part = Grid(_LL, (-100.0, -99.0), (30.0, 31.0), 100, 100)
    shape = Polygon([(-99.99, 30.0), (-99.96, 30.0), (-99.975, 30.027)])
    whole, cut = ground(shape, _LL, _MRMS), ground(shape, _LL, part)
    assert (cut.columns + 3000).tolist() == whole.columns.tolist()
    assert (cut.rows + 1000).tolist() == whole.rows.tolist()
    assert cut.parts / cut.whole == pytest.approx(whole.parts / whole.whole, abs=1e-9)
