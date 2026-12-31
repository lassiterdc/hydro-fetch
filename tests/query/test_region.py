"""The location, its buffer, the region on a grid, and the point and cell of a feature."""

from __future__ import annotations

import hashlib
from pathlib import Path

import geopandas
import numpy as np
import pytest
import shapely
from pyproj import Geod, Transformer
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

from hydro_fetch.failures import ConfigurationError, ProcessingError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import (
    Buffer,
    Location,
    Region,
    cell_of,
    feature_point,
    location_from,
    read_location,
    region_on,
)

GEOD = Geod(ellps="WGS84")
_DEGREE_GRID = Grid("EPSG:4326", (-180.0, 180.0), (0.0, 60.0), 360, 60)


def _frame(geometries: list[object], crs: str | None = "EPSG:4326") -> geopandas.GeoDataFrame:
    return geopandas.GeoDataFrame(geometry=list(geometries), crs=crs)


def _location(
    geometries: list[object], kind: str = "polygon", crs: str = "EPSG:4326", digest: str = "digest"
) -> Location:
    return location_from(_frame(geometries, crs), kind, digest)


def _refused(call) -> ConfigurationError:
    with pytest.raises(ConfigurationError) as caught:
        call()
    return caught.value


def _midpoints_of_chords(geometry: Polygon) -> list[Point]:
    ring = list(geometry.exterior.coords)
    points = []
    for index in range(len(ring) - 1):
        first = ring[index]
        second = ring[index + 1]
        points.append(Point((first[0] + second[0]) / 2.0, (first[1] + second[1]) / 2.0))
    return points


# ---------------------------------------------------------------- reading a location


def test_a_file_and_a_frame_give_one_location_and_the_file_digest(tmp_path: Path):
    path = tmp_path / "location.geojson"
    _frame([box(-80.0, 36.0, -78.0, 38.0)]).to_file(path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()

    from_file = read_location(path, "polygon")
    frame = geopandas.read_file(path)
    from_frame = location_from(frame, "polygon", from_file.digest)

    assert from_file == from_frame
    assert from_file.kind == "polygon"
    assert from_file.digest == expected
    assert shapely.to_wkb(from_file.geometry) == shapely.to_wkb(from_frame.geometry)


def test_coordinates_are_rounded_to_a_tenth_of_a_millimetre():
    location = _location([Point(1.0000000004, 2.0000000006)], kind="points")
    assert location.geometry.x == 1.0
    assert location.geometry.y == 2.000000001

    one = _location([Point(283.7, 38.5)], kind="points")
    other = _location([Point(-76.3, 38.5)], kind="points")
    assert shapely.to_wkb(one.geometry) == shapely.to_wkb(other.geometry)


def test_a_triangle_in_virginia_in_both_longitude_forms_gives_the_same_bytes():
    east = Polygon([(283.7, 36.0), (285.0, 37.0), (284.0, 38.0)])
    west = Polygon([(-76.3, 36.0), (-75.0, 37.0), (-76.0, 38.0)])
    first = _location([east])
    second = _location([west])
    assert shapely.to_wkb(first.geometry) == shapely.to_wkb(second.geometry)

    grid = Grid("EPSG:4326", (0.0, 360.0), (0.0, 60.0), 360, 60)
    one = region_on(first, {"distance": 0.5, "unit": "degrees"}, grid)
    two = region_on(second, {"distance": 0.5, "unit": "degrees"}, grid)
    assert shapely.to_wkb(one.geometry) == shapely.to_wkb(two.geometry)
    assert one.rectangle == pytest.approx(two.rectangle)


def test_a_box_across_greenwich_gives_the_same_shape_as_the_file_split_at_zero():
    single = _location([box(-10.0, 40.0, 10.0, 50.0)])
    split = _location([box(-10.0, 40.0, 0.0, 50.0), box(0.0, 40.0, 10.0, 50.0)])
    assert single.geometry.equals(split.geometry)
    assert single.geometry.bounds == split.geometry.bounds


def test_the_narrowest_longitude_range_across_180_and_0_is_taken():
    across_180 = _location([Point(179.9, 10.0), Point(-179.9, 10.0)], kind="points")
    assert across_180.geometry.bounds == pytest.approx((179.9, 10.0, 180.1, 10.0), abs=1e-9)

    across_0 = _location([Point(175.0, 10.0), Point(185.0, 10.0)], kind="points")
    assert across_0.geometry.bounds == pytest.approx((175.0, 10.0, 185.0, 10.0), abs=1e-9)

    from_360 = _location([Point(190.0, 10.0), Point(200.0, 10.0)], kind="points")
    assert from_360.geometry.bounds == pytest.approx((-170.0, 10.0, -160.0, 10.0), abs=1e-9)


def test_an_edge_of_180_degrees_or_more_in_a_file_in_degrees_is_refused_with_its_corners():
    error = _refused(lambda: _location([box(-100.0, 0.0, 100.0, 1.0)]))
    assert len(error.problems) == 1
    problem = error.problems[0]
    assert problem.where == "location.feature[0]"
    assert "180" in problem.message
    first, second = problem.value
    assert first[1] == second[1]
    assert abs(second[0] - first[0]) == 200.0
    assert {first[0], second[0]} == {-100.0, 100.0}
    assert "-100.0" in str(error) and "100.0" in str(error)

    exactly = _refused(lambda: _location([Polygon([(0.0, 0.0), (180.0, 0.0), (180.0, 1.0), (0.0, 1.0)])]))
    assert "180" in exactly.problems[0].message

    with_corner = Polygon(
        [(-100.0, 0.0), (0.0, 0.0), (100.0, 0.0), (100.0, 1.0), (0.0, 1.0), (-100.0, 1.0), (-100.0, 0.0)]
    )
    accepted = _location([with_corner])
    assert accepted.geometry.bounds == pytest.approx((-100.0, 0.0, 100.0, 1.0), abs=1e-9)

    points = _location([Point(-80.0, 0.0), Point(80.0, 0.0)], kind="points")
    assert points.geometry.bounds == pytest.approx((-80.0, 0.0, 80.0, 0.0), abs=1e-9)


def test_a_file_with_several_layers_is_refused(tmp_path: Path):
    path = tmp_path / "multi.gpkg"
    _frame([box(0.0, 0.0, 1.0, 1.0)]).to_file(path, layer="one")
    _frame([box(0.0, 0.0, 1.0, 1.0)]).to_file(path, layer="two")
    error = _refused(lambda: read_location(path, "polygon"))
    assert error.problems[0].where == "location.file"
    assert "several layers" in error.problems[0].message
    assert error.problems[0].value == ["one", "two"]


def test_a_location_without_a_coordinate_system_is_refused():
    error = _refused(lambda: location_from(_frame([box(0.0, 0.0, 1.0, 1.0)], crs=None), "polygon", "d"))
    assert error.problems[0].where == "location.crs"
    assert "coordinate system" in error.problems[0].message


def test_a_location_with_no_feature_is_refused():
    error = _refused(lambda: location_from(_frame([], crs="EPSG:4326"), "polygon", "d"))
    assert error.problems[0].where == "location"
    assert "no feature" in error.problems[0].message


def test_an_empty_shape_is_refused_with_its_place():
    error = _refused(lambda: _location([box(0.0, 0.0, 1.0, 1.0), Polygon()]))
    assert [problem.where for problem in error.problems] == ["location.feature[1]"]
    assert "empty" in error.problems[0].message


def test_lines_and_mixed_types_are_refused_with_their_places():
    lines = _refused(lambda: _location([LineString([(0.0, 0.0), (1.0, 1.0)]), box(0.0, 0.0, 1.0, 1.0)]))
    assert [problem.where for problem in lines.problems] == ["location.feature[0]"]
    assert "LineString" in lines.problems[0].message

    mixed = _refused(lambda: _location([Point(0.0, 0.0), box(0.0, 0.0, 1.0, 1.0)], kind="points"))
    assert [problem.where for problem in mixed.problems] == ["location.feature[1]"]
    assert "not points" in mixed.problems[0].message


def test_a_kind_other_than_the_one_stated_and_an_unknown_kind_are_refused():
    wrong = _refused(lambda: _location([box(0.0, 0.0, 1.0, 1.0)], kind="points"))
    assert wrong.problems[0].where == "location.feature[0]"
    assert "not points" in wrong.problems[0].message

    unknown = _refused(lambda: _location([box(0.0, 0.0, 1.0, 1.0)], kind="line"))
    assert unknown.problems[0].where == "location.kind"
    assert "points or polygon" in unknown.problems[0].message


def test_an_outline_that_crosses_itself_is_refused_with_its_place():
    bowtie = Polygon([(0.0, 0.0), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0), (0.0, 0.0)])
    error = _refused(lambda: _location([box(0.0, 0.0, 1.0, 1.0), bowtie]))
    assert [problem.where for problem in error.problems] == ["location.feature[1]"]
    assert "crosses itself" in error.problems[0].message
    assert isinstance(error.problems[0].value, str) and error.problems[0].value


def test_every_problem_of_one_file_is_reported_together():
    bowtie = Polygon([(0.0, 0.0), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0), (0.0, 0.0)])
    frame = _frame(
        [
            LineString([(0.0, 0.0), (1.0, 1.0)]),
            bowtie,
            Polygon(),
            box(-100.0, 0.0, 100.0, 1.0),
        ]
    )
    error = _refused(lambda: location_from(frame, "polygon", "d"))
    assert [problem.where for problem in error.problems] == [f"location.feature[{index}]" for index in range(4)]
    assert "LineString" in error.problems[0].message
    assert "crosses itself" in error.problems[1].message
    assert "empty" in error.problems[2].message
    assert "180" in error.problems[3].message


def test_a_file_in_a_map_projection_gets_corners_along_its_edges_before_degrees():
    source_box = box(-500000.0, -500000.0, 500000.0, 500000.0)
    location = _location([source_box], crs="EPSG:5070")
    assert len(location.geometry.exterior.coords) > 100

    to_projected = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)

    def projected(geometry):
        dense = shapely.segmentize(geometry, 0.001)

        def apply(coords):
            x, y = to_projected.transform(coords[:, 0], coords[:, 1])
            return np.column_stack([x, y])

        return shapely.transform(dense, apply)

    assert projected(location.geometry).hausdorff_distance(source_box) < 1.0

    to_degrees = Transformer.from_crs("EPSG:5070", "EPSG:4326", always_xy=True)
    corners = [
        to_degrees.transform(x, y)
        for x, y in [(-500000.0, -500000.0), (500000.0, -500000.0), (500000.0, 500000.0), (-500000.0, 500000.0)]
    ]
    assert projected(Polygon(corners)).hausdorff_distance(source_box) > 1000.0


def test_the_digest_of_a_shapefile_covers_its_sidecars(tmp_path: Path):
    path = tmp_path / "location.shp"
    _frame([box(-80.0, 36.0, -78.0, 38.0)]).to_file(path)
    sidecars = [path.with_suffix(extension) for extension in (".shp", ".shx", ".dbf", ".prj", ".cpg")]
    assert all(item.exists() for item in sidecars)
    expected = hashlib.sha256(b"".join(item.read_bytes() for item in sidecars)).hexdigest()
    location = read_location(path, "polygon")
    assert location.digest == expected

    without_cpg = tmp_path / "plain"
    without_cpg.mkdir()
    for item in sidecars[:-1]:
        (without_cpg / item.name).write_bytes(item.read_bytes())
    plain = read_location(without_cpg / "location.shp", "polygon")
    expected_plain = hashlib.sha256(b"".join(item.read_bytes() for item in sidecars[:-1])).hexdigest()
    assert plain.digest == expected_plain
    assert plain.digest != location.digest


# ---------------------------------------------------------------- the buffer


def test_a_buffer_in_degrees_grows_the_four_bounds_by_exactly_that_number():
    location = _location([box(-10.0, 30.0, 0.0, 40.0)], digest="abc")
    region = region_on(location, {"distance": 2, "unit": "degrees"}, _DEGREE_GRID)
    assert isinstance(region, Region)
    assert region.rectangle == pytest.approx((-12.0, 28.0, 2.0, 42.0), abs=1e-9)
    assert region.geometry.bounds == pytest.approx((-12.0, 28.0, 2.0, 42.0), abs=1e-9)
    assert region.geometry.geom_type == "Polygon"
    assert region.kind == "polygon"
    assert region.buffer == Buffer(2.0, "degrees")
    assert region.digest == "abc"
    assert "degrees" in region.rule

    bare = region_on(location, None, _DEGREE_GRID)
    assert bare.rectangle == pytest.approx((-10.0, 30.0, 0.0, 40.0), abs=1e-9)
    assert bare.buffer is None
    assert "no buffer" in bare.rule


def test_a_location_of_points_needs_a_buffer():
    location = _location([Point(-80.0, 40.0)], kind="points")
    error = _refused(lambda: region_on(location, None, _DEGREE_GRID))
    assert error.problems[0].where == "location.buffer"
    assert "points" in error.problems[0].message


@pytest.mark.parametrize(
    ("buffer", "word"),
    [
        ({"distance": 5}, "unit"),
        ({"distance": 5, "unit": ""}, "unit"),
        ({"distance": 5, "unit": "miles"}, "unit"),
        ({"distance": -1, "unit": "km"}, "negative"),
        ({"distance": "5", "unit": "km"}, "number"),
        (Buffer(5, None), "unit"),
    ],
)
def test_a_bad_buffer_is_refused(buffer, word: str):
    location = _location([box(-10.0, 30.0, 0.0, 40.0)])
    error = _refused(lambda: region_on(location, buffer, _DEGREE_GRID))
    assert any(word in problem.message for problem in error.problems)
    assert all(problem.where == "location.buffer" for problem in error.problems)


def test_a_buffer_of_zero_is_allowed():
    polygon = _location([box(-10.0, 30.0, 0.0, 40.0)])
    unchanged = region_on(polygon, {"distance": 0, "unit": "km"}, _DEGREE_GRID)
    assert unchanged.geometry.equals(polygon.geometry)
    assert unchanged.rectangle == pytest.approx((-10.0, 30.0, 0.0, 40.0), abs=1e-9)

    zero_degrees = region_on(polygon, {"distance": 0, "unit": "degrees"}, _DEGREE_GRID)
    assert zero_degrees.rectangle == pytest.approx((-10.0, 30.0, 0.0, 40.0), abs=1e-9)

    point = _location([Point(-80.0, 40.0)], kind="points")
    zero_points = region_on(point, {"distance": 0, "unit": "km"}, _DEGREE_GRID)
    assert zero_points.rectangle == pytest.approx((-80.0, 40.0, -80.0, 40.0), abs=1e-9)


def test_a_kilometre_buffer_that_would_reach_a_pole_is_refused():
    near_pole = _location([Point(0.0, 89.9)], kind="points")
    error = _refused(lambda: region_on(near_pole, {"distance": 50, "unit": "km"}, _DEGREE_GRID))
    assert error.problems[0].where == "location.buffer"
    assert "pole" in error.problems[0].message

    far = _location([Point(-80.0, 40.0)], kind="points")
    assert region_on(far, {"distance": 50, "unit": "km"}, _DEGREE_GRID).geometry.geom_type == "Polygon"


def test_each_circle_has_128_corners_drawn_around_the_true_circle():
    centre = (-80.0, 40.0)
    location = _location([Point(*centre)], kind="points")
    region = region_on(location, {"distance": 50, "unit": "km"}, _DEGREE_GRID)
    circle = region.geometry
    assert circle.geom_type == "Polygon"
    assert len(circle.exterior.coords) - 1 == 128

    expected_vertex = 50000.0 / np.cos(np.pi / 128)
    vertices = list(circle.exterior.coords)[:-1]
    vertex_distances = [GEOD.inv(centre[0], centre[1], lon, lat)[2] for lon, lat in vertices]
    assert min(vertex_distances) == pytest.approx(expected_vertex, abs=0.5)
    assert max(vertex_distances) == pytest.approx(expected_vertex, abs=0.5)

    chord_distances = [GEOD.inv(centre[0], centre[1], point.x, point.y)[2] for point in _midpoints_of_chords(circle)]
    assert min(chord_distances) >= 50000.0 - 0.5

    for azimuth in range(0, 360, 15):
        lon, lat, _ = GEOD.fwd(centre[0], centre[1], azimuth, 49999.0)
        assert circle.contains(Point(lon, lat))
        far_lon, far_lat, _ = GEOD.fwd(centre[0], centre[1], azimuth, 50250.0)
        assert not circle.contains(Point(far_lon, far_lat))


@pytest.mark.parametrize("wide", [False, True], ids=["2000-km-wide", "59-degrees-wide"])
def test_a_kilometre_buffer_is_within_half_a_percent_and_never_short(wide: bool):
    if wide:
        shape = box(-125.0, 25.0, -66.0, 49.0)
        outward = [
            (-125.0, 25.0, 225.0),
            (-95.0, 25.0, 180.0),
            (-66.0, 25.0, 135.0),
            (-66.0, 37.0, 90.0),
            (-66.0, 49.0, 45.0),
            (-95.0, 49.0, 0.0),
            (-125.0, 49.0, 315.0),
            (-125.0, 37.0, 270.0),
        ]
        samples = [(lon, lat) for lon in (-125.0, -95.0, -66.0) for lat in (25.0, 37.0, 49.0)]
    else:
        shape = box(-105.0, 35.0, -85.0, 45.0)
        outward = [
            (-105.0, 35.0, 225.0),
            (-95.0, 35.0, 180.0),
            (-85.0, 35.0, 135.0),
            (-85.0, 40.0, 90.0),
            (-85.0, 45.0, 45.0),
            (-95.0, 45.0, 0.0),
            (-105.0, 45.0, 315.0),
            (-105.0, 40.0, 270.0),
        ]
        samples = [(lon, lat) for lon in (-105.0, -95.0, -85.0) for lat in (35.0, 40.0, 45.0)]

    location = _location([shape])
    region = region_on(location, {"distance": 50, "unit": "km"}, _DEGREE_GRID)
    buffered = region.geometry

    for lon, lat in samples:
        for azimuth in range(0, 360, 45):
            inside_lon, inside_lat, _ = GEOD.fwd(lon, lat, azimuth, 49999.0)
            assert buffered.contains(Point(inside_lon, inside_lat))

    for lon, lat, azimuth in outward:
        beyond_lon, beyond_lat, _ = GEOD.fwd(lon, lat, azimuth, 50250.0)
        assert not buffered.contains(Point(beyond_lon, beyond_lat))


# ---------------------------------------------------------------- the region on a grid


def test_points_at_179_9_and_minus_179_9_give_a_rectangle_0_8_wide_in_both_forms():
    first = _location([Point(179.9, 10.0), Point(-179.9, 10.0)], kind="points")
    second = _location([Point(179.9, 10.0), Point(180.1, 10.0)], kind="points")
    grid = Grid("EPSG:4326", (0.0, 360.0), (0.0, 60.0), 360, 60)

    one = region_on(first, {"distance": 0.3, "unit": "degrees"}, grid)
    two = region_on(second, {"distance": 0.3, "unit": "degrees"}, grid)
    assert one.rectangle == pytest.approx((179.6, 9.7, 180.4, 10.3), abs=1e-9)
    assert two.rectangle == pytest.approx((179.6, 9.7, 180.4, 10.3), abs=1e-9)
    assert one.rectangle[2] - one.rectangle[0] == pytest.approx(0.8, abs=1e-9)
    assert two.rectangle[2] - two.rectangle[0] == pytest.approx(0.8, abs=1e-9)


def test_a_grid_cut_at_that_line_refuses_the_region_and_never_widens_it():
    grid = Grid("EPSG:4326", (-180.0, 180.0), (0.0, 60.0), 360, 60)
    for points in ([Point(179.9, 10.0), Point(-179.9, 10.0)], [Point(179.9, 10.0), Point(180.1, 10.0)]):
        location = _location(points, kind="points")
        error = _refused(lambda location=location: region_on(location, {"distance": 0.3, "unit": "degrees"}, grid))
        assert error.problems[0].where == "region"
        assert error.problems[0].message == "the grid is cut inside the region"
        turns = error.problems[0].value[1]
        assert -360 in turns and 0 in turns


def test_a_region_on_a_degree_grid_is_moved_by_whole_turns_to_overlap():
    points = _location([Point(179.9, 10.0), Point(-179.9, 10.0)], kind="points")
    west = Grid("EPSG:4326", (-360.0, 0.0), (0.0, 60.0), 360, 60)
    moved = region_on(points, {"distance": 0.3, "unit": "degrees"}, west)
    assert moved.rectangle == pytest.approx((-180.4, 9.7, -179.6, 10.3), abs=1e-9)
    assert moved.geometry.bounds == pytest.approx((-180.4, 9.7, -179.6, 10.3), abs=1e-9)
    assert "-1 whole turns" in moved.rule

    shape = _location([box(10.0, 30.0, 20.0, 40.0)])
    east = Grid("EPSG:4326", (370.0, 380.0), (0.0, 60.0), 10, 60)
    shifted = region_on(shape, None, east)
    assert shifted.rectangle == pytest.approx((370.0, 30.0, 380.0, 40.0), abs=1e-9)
    assert "1 whole turns" in shifted.rule


def test_a_region_with_no_overlap_is_a_processing_failure():
    shape = _location([box(10.0, 30.0, 20.0, 40.0)])
    grid = Grid("EPSG:4326", (100.0, 120.0), (0.0, 60.0), 20, 60)
    with pytest.raises(ProcessingError) as caught:
        region_on(shape, None, grid)
    assert caught.value.exit_status == 3
    assert "overlap" in str(caught.value)


def test_a_region_partly_beyond_a_degree_grid_is_kept_as_it_is():
    shape = _location([box(175.0, 30.0, 185.0, 40.0)])
    grid = Grid("EPSG:4326", (0.0, 180.0), (0.0, 60.0), 180, 60)
    region = region_on(shape, None, grid)
    assert region.rectangle == pytest.approx((175.0, 30.0, 185.0, 40.0), abs=1e-9)
    assert region.geometry.bounds == pytest.approx((175.0, 30.0, 185.0, 40.0), abs=1e-9)


def test_a_projected_grid_adds_corners_and_moves_the_rectangle_outward():
    shape = _location([box(-108.5, 20.0, -83.5, 35.0)], digest="dg")
    grid = Grid("EPSG:5070", (-3000000.0, 3000000.0), (0.0, 3000000.0), 7500, 3750)
    region = region_on(shape, None, grid)

    assert region.kind == "polygon"
    assert region.digest == "dg"
    assert region.buffer is None
    assert "EPSG:5070" in region.rule and "deviation" in region.rule

    to_projected = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)

    def project(geometry):
        def apply(coords):
            x, y = to_projected.transform(coords[:, 0], coords[:, 1])
            return np.column_stack([x, y])

        return shapely.transform(geometry, apply)

    dense = shapely.segmentize(shape.geometry, 0.001)
    reference = project(dense).bounds
    corners = project(shape.geometry).bounds
    rectangle = region.rectangle

    assert rectangle[0] <= reference[0] and rectangle[1] <= reference[1]
    assert rectangle[2] >= reference[2] and rectangle[3] >= reference[3]
    assert 0.0 <= reference[0] - rectangle[0] < 100.0
    assert 0.0 <= reference[1] - rectangle[1] < 100.0
    assert 0.0 <= rectangle[2] - reference[2] < 100.0
    assert 0.0 <= rectangle[3] - reference[3] < 100.0
    assert corners[1] - reference[1] > 30000.0
    geometry_bounds = region.geometry.bounds
    assert geometry_bounds[0] >= rectangle[0] and geometry_bounds[1] >= rectangle[1]
    assert geometry_bounds[2] <= rectangle[2] and geometry_bounds[3] <= rectangle[3]


def test_a_projection_cut_through_the_region_is_refused():
    grid = Grid("EPSG:5070", (-3000000.0, 3000000.0), (0.0, 3000000.0), 7500, 3750)
    for shape in (box(80.0, 10.0, 90.0, 20.0), box(83.9, 20.0, 84.1, 25.0)):
        location = _location([shape])
        error = _refused(lambda location=location: region_on(location, None, grid))
        assert error.problems[0].where == "region"
        assert error.problems[0].message == "the grid is cut inside the region"


def test_a_region_outside_a_projected_grid_is_a_processing_failure():
    shape = _location([box(-100.0, 30.0, -90.0, 40.0)])
    grid = Grid("EPSG:5070", (5000000.0, 6000000.0), (5000000.0, 6000000.0), 100, 100)
    with pytest.raises(ProcessingError) as caught:
        region_on(shape, None, grid)
    assert caught.value.exit_status == 3
    assert "overlap" in str(caught.value)


def test_a_region_partly_beyond_a_projected_grid_is_kept_as_it_is():
    shape = _location([box(-100.0, 30.0, -90.0, 40.0)])
    grid = Grid("EPSG:5070", (-1000000.0, 1000000.0), (0.0, 1200000.0), 200, 120)
    region = region_on(shape, None, grid)
    assert region.geometry.bounds[3] > 1200000.0
    assert region.rectangle[3] >= region.geometry.bounds[3]


# ---------------------------------------------------------------- the point of a feature and the cell of a point


def test_feature_point_of_a_point_is_itself():
    plain = feature_point(Point(-76.3, 38.5), "EPSG:4326")
    assert (plain.x, plain.y) == pytest.approx((-76.3, 38.5), abs=1e-9)

    to_projected = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)
    x, y = to_projected.transform(-76.3, 38.5)
    from_projected = feature_point(Point(x, y), "EPSG:5070")
    assert (from_projected.x, from_projected.y) == pytest.approx((-76.3, 38.5), abs=1e-6)


def test_feature_point_of_a_box_across_180_is_180():
    forms = [
        box(179.0, 0.0, 181.0, 1.0),
        MultiPolygon([box(179.0, 0.0, 180.0, 1.0), box(-180.0, 0.0, -179.0, 1.0)]),
        box(-181.0, 0.0, -179.0, 1.0),
    ]
    points = [feature_point(shape, "EPSG:4326") for shape in forms]
    for point in points:
        assert point.x == pytest.approx(180.0, abs=1e-6)
        assert point.y == pytest.approx(0.5, abs=1e-3)
    for point in points[1:]:
        assert point.x == pytest.approx(points[0].x, abs=1e-6)
        assert point.y == pytest.approx(points[0].y, abs=1e-3)


def test_feature_point_of_a_box_around_each_pole_is_the_pole():
    north = feature_point(box(-100000.0, -100000.0, 100000.0, 100000.0), "EPSG:3413")
    assert north.y > 89.999
    south = feature_point(box(-100000.0, -100000.0, 100000.0, 100000.0), "EPSG:3031")
    assert south.y < -89.999


def test_feature_point_of_an_area_is_the_centre_of_the_ground_area_not_the_vertices():
    square = box(-80.0, 30.0, -78.0, 32.0)
    extra_corner = Polygon([(-80.0, 30.0), (-79.3, 30.0), (-78.0, 30.0), (-78.0, 32.0), (-80.0, 32.0)])
    centre = feature_point(square, "EPSG:4326")
    other = feature_point(extra_corner, "EPSG:4326")
    assert centre.x == pytest.approx(-79.0, abs=1e-3)
    assert centre.y == pytest.approx(31.0, abs=0.01)
    assert other.x == pytest.approx(centre.x, abs=1e-4)
    assert other.y == pytest.approx(centre.y, abs=1e-4)


def test_feature_point_refuses_a_line_and_an_empty_shape():
    with pytest.raises(ConfigurationError):
        feature_point(LineString([(0.0, 0.0), (1.0, 1.0)]), "EPSG:4326")
    with pytest.raises(ConfigurationError):
        feature_point(Polygon(), "EPSG:4326")


def test_cell_of_follows_the_border_rule_of_reduction():
    grid = Grid("EPSG:4326", (-130.0, -60.0), (30.0, 40.0), 7000, 1000)
    assert cell_of((-130.0, 35.0), grid) == (0, 500)
    assert cell_of((-129.99, 35.0), grid) == (1, 500)
    assert cell_of((-60.0, 35.0), grid) == (6999, 500)
    assert cell_of((-129.5, 35.0), grid) == (50, 500)
    assert cell_of((-100.0, 35.0), grid) == (3000, 500)
    assert cell_of((-100.0, 30.0), grid) == (3000, 0)
    assert cell_of((-100.0, 40.0), grid) == (3000, 999)
    assert cell_of((-60.0, 40.0), grid) == (6999, 999)
    assert cell_of((-130.0, 40.0), grid) == (0, 999)
    assert cell_of((-106.0, 35.0), grid) == (2400, 500)

    cell = 0.01
    tolerance = 1e-6 * cell
    assert cell_of((-129.5 - 0.5 * tolerance, 35.0), grid) == (50, 500)
    assert cell_of((-129.5 - 2.0 * tolerance, 35.0), grid) == (49, 500)
    assert cell_of((-130.0 - 0.5 * tolerance, 35.0), grid) == (0, 500)
    assert cell_of((-60.0 + 0.5 * tolerance, 35.0), grid) == (6999, 500)

    assert cell_of((-130.01, 35.0), grid) is None
    assert cell_of((-59.99, 35.0), grid) is None
    assert cell_of((-100.0, 40.01), grid) is None
    assert cell_of((-100.0, 29.99), grid) is None


def test_cell_of_gives_180_and_minus_180_the_same_cell():
    shifted = Grid("EPSG:4326", (170.0, 190.0), (0.0, 20.0), 20, 20)
    assert cell_of((180.0, 10.0), shifted) == (10, 10)
    assert cell_of((-180.0, 10.0), shifted) == (10, 10)

    whole = Grid("EPSG:4326", (-180.0, 180.0), (0.0, 20.0), 360, 20)
    assert cell_of((180.0, 10.0), whole) == (359, 10)
    assert cell_of((-180.0, 10.0), whole) == (359, 10)


def test_cell_of_on_a_projected_grid():
    grid = Grid("EPSG:5070", (-2000000.0, 2000000.0), (0.0, 3000000.0), 4000, 3000)
    to_degrees = Transformer.from_crs("EPSG:5070", "EPSG:4326", always_xy=True)

    lon, lat = to_degrees.transform(-1000000.0, 1000000.0)
    assert cell_of((lon, lat), grid) == (1000, 1000)
    assert cell_of(Point(lon, lat), grid) == (1000, 1000)

    outside_lon, outside_lat = to_degrees.transform(3000000.0, 1000000.0)
    assert cell_of((outside_lon, outside_lat), grid) is None

    to_projected = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)
    x, y = to_projected.transform(-96.0, 40.0)
    assert cell_of((-96.0, 40.0), grid) == (int((x + 2000000.0) // 1000.0), int(y // 1000.0))
