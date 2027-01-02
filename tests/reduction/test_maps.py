"""The two ways of making a map."""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import implementation, resolve
from hydro_fetch.query.region import Features, cell_of, cells_sharing_ground, feature_point
from hydro_fetch.reduction.maps import area_mean, one_cell

# Cells of one degree from 80 to 76 degrees west and from 30 to 34 degrees north.
_GRID = Grid("EPSG:4326", (-80.0, -76.0), (30.0, 34.0), 4, 4)


def _features(*shapes: BaseGeometry, names: tuple[str, ...] | None = None) -> Features:
    names = names or tuple(f"f{index}" for index in range(len(shapes)))
    return Features(names, shapes, "EPSG:4326", "the test", "digest")


@pytest.mark.parametrize(
    ("point", "cell"),
    [
        (Point(-79.0, 30.5), (1, 0)),
        (Point(-79.5, 31.0), (0, 1)),
        (Point(-79.0, 31.0), (1, 1)),
        (Point(-80.0, 30.5), (0, 0)),
        (Point(-76.0, 30.5), (3, 0)),
        (Point(-79.5, 30.0), (0, 0)),
        (Point(-79.5, 34.0), (0, 3)),
        (Point(-76.0, 34.0), (3, 3)),
    ],
    ids=["border-x", "border-y", "corner", "west", "east", "south", "north", "north-east"],
)
def test_a_point_on_a_border_takes_one_cell(point: Point, cell: tuple[int, int]):
    made = one_cell(_features(point), _GRID)
    assert (made.column[0], made.row[0]) == cell
    assert made.areas == (None,)
    assert (made.weight.tolist(), made.cell_inside.tolist(), made.marks) == ([1.0], [True], "carry")
    assert (made.x[0], made.y[0]) == (-79.5 + cell[0], 30.5 + cell[1])


def test_180_and_minus_180_are_the_same_place():
    globe = Grid("EPSG:4326", (-180.0, 180.0), (-90.0, 90.0), 360, 180)
    made = one_cell(_features(Point(180.0, 10.5), Point(-180.0, 10.5)), globe)
    assert made.column[0] == made.column[1]
    assert made.points[0] == made.points[1]


@pytest.mark.parametrize("way", [one_cell, area_mean])
def test_every_feature_beyond_the_grid_is_named(way):
    features = _features(box(-79.5, 30.5, -79.2, 30.8), box(0.0, 0.0, 1.0, 1.0), box(5.0, 0.0, 6.0, 1.0))
    with pytest.raises(ConfigurationError) as caught:
        way(features, _GRID)
    assert [problem.where for problem in caught.value.problems] == ["features.feature[f1]", "features.feature[f2]"]


def test_the_area_mean_is_refused_for_points():
    with pytest.raises(ConfigurationError) as caught:
        area_mean(_features(Point(-79.5, 30.5), Point(-78.5, 30.5)), _GRID)
    assert [problem.message for problem in caught.value.problems] == ["the shape has no area"] * 2


def test_the_cells_of_an_area_are_those_query_counts():
    shape = Polygon([(-79.6, 30.4), (-76.4, 30.4), (-76.4, 33.6)])
    made = area_mean(_features(shape, box(-79.0, 31.0, -78.0, 32.0)), _GRID)
    columns, rows = cells_sharing_ground(shape, "EPSG:4326", _GRID)
    assert made.column[made.feature == 0].tolist() == columns.tolist()
    assert made.row[made.feature == 0].tolist() == rows.tolist()
    assert list(zip(made.column[made.feature == 1], made.row[made.feature == 1], strict=True)) == [(1, 1)]
    assert made.weight[made.feature == 0].sum() == pytest.approx(1.0, abs=2e-7)  # corners every tenth of a degree
    assert made.areas == made.whole
    assert made.marks == "share"


def test_one_cell_of_an_area_is_the_cell_of_its_centre():
    shape = Polygon([(-79.6, 30.4), (-76.4, 30.4), (-76.4, 33.6)])
    made = one_cell(_features(shape), _GRID)
    assert (made.column[0], made.row[0]) == cell_of(feature_point(shape, "EPSG:4326"), _GRID)
    assert made.areas[0] == pytest.approx(area_mean(_features(shape), _GRID).areas[0], rel=1e-12)
    assert made.whole == (1.0,)


@pytest.mark.parametrize("way", [one_cell, area_mean])
def test_the_order_of_the_features_changes_no_bit(way):
    shapes = [box(-79.7, 30.2, -78.3, 31.9), box(-78.55, 31.15, -76.2, 33.9), box(-77.9, 30.1, -77.1, 30.2)]
    forward = way(_features(*shapes, names=("a", "b", "c")), _GRID)
    back = way(_features(*shapes[::-1], names=("c", "b", "a")), _GRID)
    for index, name in enumerate(forward.names):
        first, second = forward.feature == index, back.feature == back.names.index(name)
        for field in ("column", "row", "x", "y", "part", "weight"):
            assert np.array_equal(getattr(forward, field)[first], getattr(back, field)[second])


def test_two_grids_give_two_maps_from_the_features():
    shape = box(-79.5, 30.5, -78.5, 31.5)
    coarse = area_mean(_features(shape), _GRID)
    fine = area_mean(_features(shape), Grid("EPSG:4326", (-80.0, -76.0), (30.0, 34.0), 8, 8))
    assert (coarse.column.size, fine.column.size) == (4, 4)
    assert fine.cell_inside.all() and not coarse.cell_inside.any()


def test_the_registered_ways_make_the_maps():
    for name, way in (("one_cell", one_cell), ("area_mean", area_mean)):
        step = resolve("cell_to_feature", name, {"smallest_share": 0.5, "features_digest": "d"})
        assert implementation(step) is way
