"""Reviewer cases: longitudes that the edges or the buffer carry, cut grids and the file digest."""

from __future__ import annotations

from pathlib import Path

import geopandas
import pytest
from shapely.geometry import Point, Polygon, box

from hydro_fetch.failures import ConfigurationError, ProcessingError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Location, location_from, read_location, region_on

_FROM_ZERO = Grid("EPSG:4326", (0.0, 360.0), (-90.0, 90.0), 360, 180)
_FROM_MINUS_180 = Grid("EPSG:4326", (-180.0, 180.0), (-90.0, 90.0), 360, 180)


def _location(geometries: list[object], kind: str = "polygon", crs: str = "EPSG:4326") -> Location:
    return location_from(geopandas.GeoDataFrame(geometry=geometries, crs=crs), kind, "digest")


@pytest.mark.parametrize("longitude", [179.9, 180.1, -179.9])
def test_a_kilometre_buffer_across_180_stays_one_narrow_region(longitude: float):
    location = _location([Point(longitude, 10.0)], kind="points")
    region = region_on(location, {"distance": 50, "unit": "km"}, _FROM_ZERO)
    assert region.geometry.is_valid
    assert region.rectangle[2] - region.rectangle[0] == pytest.approx(0.912, abs=0.01)


def test_a_kilometre_buffer_of_an_outline_across_180_stays_one_narrow_region():
    location = _location([box(179.5, 10.0, 180.5, 11.0)])
    region = region_on(location, {"distance": 50, "unit": "km"}, _FROM_ZERO)
    assert region.geometry.is_valid
    assert region.rectangle[2] - region.rectangle[0] == pytest.approx(1.92, abs=0.02)


def test_edges_under_180_degrees_are_never_cut_by_the_longitude_range():
    # The remedy of the long-edge refusal: a corner in between. 340 degrees wide, edges of 170.
    shape = Polygon([(-170.0, 0.0), (0.0, 0.0), (170.0, 0.0), (170.0, 10.0), (0.0, 10.0), (-170.0, 10.0)])
    location = _location([shape])
    assert location.geometry.is_valid
    assert location.geometry.bounds == pytest.approx((-170.0, 0.0, 170.0, 10.0), abs=1e-9)
    assert location.geometry.area == pytest.approx(3400.0)


def test_a_flat_row_of_points_across_the_cut_of_a_grid_is_refused():
    location = _location([Point(179.9, 10.0), Point(180.1, 10.0)], kind="points")
    with pytest.raises(ConfigurationError):
        region_on(location, {"distance": 0, "unit": "km"}, _FROM_MINUS_180)


def test_a_projected_outline_around_a_pole_is_not_returned_as_a_broken_shape():
    try:
        location = _location([box(-1e5, -1e5, 1e5, 1e5)], crs="EPSG:3413")
    except ConfigurationError:
        return
    assert location.geometry.is_valid


def test_the_digest_covers_the_sidecars_of_a_shapefile_with_upper_case_names(tmp_path: Path):
    frame = geopandas.GeoDataFrame(geometry=[box(-80.0, 36.0, -78.0, 38.0)], crs="EPSG:4326")
    frame.to_file(tmp_path / "area.shp")
    for item in list(tmp_path.iterdir()):
        item.rename(tmp_path / f"AREA{item.suffix.upper()}")
    path = tmp_path / "AREA.SHP"
    before = read_location(path, "polygon").digest
    projection = tmp_path / "AREA.PRJ"
    projection.write_bytes(projection.read_bytes() + b"\n")
    assert read_location(path, "polygon").digest != before


def test_a_projected_outline_around_a_pole_is_never_returned_without_the_pole():
    # 100 km by 50 km to 200 km by 70 km about the South Pole: the pole and its neighbourhood are inside.
    try:
        location = _location([box(-1e5, -5e4, 2e5, 7e4)], crs="EPSG:3031")
    except ConfigurationError:
        return
    assert location.geometry.contains(Point(0.0, -89.9))


def test_a_region_that_only_touches_the_edge_of_a_degree_grid_does_not_overlap_it():
    location = _location([box(90.0, 10.0, 100.0, 20.0)])
    grid = Grid("EPSG:4326", (100.0, 120.0), (0.0, 60.0), 20, 60)
    with pytest.raises(ProcessingError):
        region_on(location, None, grid)


def test_a_row_of_points_that_ends_on_the_outer_edge_of_a_grid_overlaps_it():
    # The point on the edge alone is accepted, and the border rule puts it in the cell inside.
    location = _location([Point(90.0, 10.0), Point(100.0, 10.0)], kind="points")
    grid = Grid("EPSG:4326", (100.0, 120.0), (0.0, 60.0), 20, 60)
    region = region_on(location, {"distance": 0, "unit": "km"}, grid)
    assert region.rectangle == pytest.approx((90.0, 10.0, 100.0, 10.0), abs=1e-9)


@pytest.mark.parametrize(
    ("shapes", "kind", "buffer"),
    [
        ([box(80.0, 10.0, 90.0, 20.0), box(130.0, 30.0, 140.0, 40.0)], "polygon", None),
        ([Point(90.0, 70.0), Point(130.0, 20.0)], "points", {"distance": 0, "unit": "km"}),
    ],
    ids=["two-areas", "two-points"],
)
def test_parts_that_all_miss_a_grid_do_not_overlap_it_even_when_their_bounds_do(shapes, kind: str, buffer):
    grid = Grid("EPSG:4326", (100.0, 120.0), (0.0, 60.0), 20, 60)
    with pytest.raises(ProcessingError):
        region_on(_location(shapes, kind=kind), buffer, grid)


def test_a_point_on_the_outer_edge_still_overlaps_the_grid_beside_a_point_off_it():
    location = _location([Point(90.0, 10.0), Point(100.0, 20.0)], kind="points")
    grid = Grid("EPSG:4326", (100.0, 120.0), (0.0, 60.0), 20, 60)
    region = region_on(location, {"distance": 0, "unit": "km"}, grid)
    assert region.rectangle == pytest.approx((90.0, 10.0, 100.0, 20.0), abs=1e-9)


@pytest.mark.parametrize(
    "points",
    [[Point(110.0, 30.0)], [Point(105.0, 30.0), Point(110.0, 30.0)]],
    ids=["one-point", "row-of-points"],
)
def test_points_with_a_buffer_of_zero_degrees_inside_a_grid_overlap_it(points):
    # The four bounds grown by zero have no area, and a buffer of zero is allowed.
    grid = Grid("EPSG:4326", (100.0, 120.0), (0.0, 60.0), 20, 60)
    region = region_on(_location(points, kind="points"), {"distance": 0, "unit": "degrees"}, grid)
    assert region.rectangle == pytest.approx((points[0].x, 30.0, points[-1].x, 30.0), abs=1e-9)


def test_points_on_the_south_edge_across_the_cut_of_a_grid_are_still_refused():
    location = _location([Point(179.9, 0.0), Point(-179.9, 0.0)], kind="points")
    grid = Grid("EPSG:4326", (-180.0, 180.0), (0.0, 60.0), 360, 60)
    with pytest.raises(ConfigurationError):
        region_on(location, {"distance": 0, "unit": "km"}, grid)
