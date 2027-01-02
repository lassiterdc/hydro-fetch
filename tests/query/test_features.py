"""A feature file: what it gives, and every fault it is refused for."""

from __future__ import annotations

from pathlib import Path

import geopandas
import pytest
from pyproj import Transformer
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Features, cells_sharing_ground, check_features, read_features

# Cells of one degree: A is column 0, B column 1.
_GRID = Grid("EPSG:4326", (-80.0, -76.0), (30.0, 34.0), 4, 4)
_CELL_A = box(-80.0, 30.0, -79.0, 31.0)
_EVERYWHERE = box(-80.0, 30.0, -76.0, 34.0)


def _file(
    tmp_path: Path,
    shapes: list[BaseGeometry],
    names: list[str | None],
    crs: str | None = "EPSG:4326",
    stem: str = "features",
) -> Path:
    path = tmp_path / f"{stem}.gpkg"
    geopandas.GeoDataFrame({"name": names}, geometry=shapes, crs=crs).to_file(path)
    return path


def _read(path: Path, cells: str = "shares_ground", region: BaseGeometry = _EVERYWHERE, grid: Grid = _GRID) -> Features:
    return read_features(path, "name", "the model", cells, grid, region)


def _problems(path: Path, **keywords) -> tuple:
    with pytest.raises(ConfigurationError) as caught:
        _read(path, **keywords)
    return caught.value.problems


def test_names_shapes_coordinate_system_and_digest(tmp_path: Path):
    shapes = [box(-79.8, 30.2, -79.2, 30.8), box(-78.8, 31.2, -77.2, 31.8)]

    features = _read(_file(tmp_path, shapes, ["one", "two"]))

    assert features.names == ("one", "two")
    assert [shape.equals(original) for shape, original in zip(features.shapes, shapes, strict=True)] == [True, True]
    assert features.crs == "EPSG:4326"
    assert features.named_by == "the model"
    same = _read(_file(tmp_path, shapes, ["one", "two"], stem="copy"))
    renamed = _read(_file(tmp_path, shapes, ["one", "three"], stem="renamed"))
    reshaped = _read(_file(tmp_path, [shapes[0], box(-78.8, 31.2, -77.2, 31.9)], ["one", "two"], stem="reshaped"))
    assert same.digest == features.digest
    assert len({features.digest, renamed.digest, reshaped.digest}) == 3


def test_a_projected_file_gives_shapes_in_degrees(tmp_path: Path):
    forward = Transformer.from_crs("EPSG:4326", "EPSG:32617", always_xy=True)
    x, y = forward.transform(-79.5, 30.5)

    features = _read(_file(tmp_path, [Point(x, y)], ["gage"], crs="EPSG:32617"), cells="holds_point")

    assert features.shapes[0].distance(Point(-79.5, 30.5)) < 1e-8
    assert features.crs == "EPSG:32617"


def test_one_file_with_four_faults_gives_one_message_with_four(tmp_path: Path):
    bowtie = Polygon([(-79.8, 30.2), (-79.2, 30.8), (-79.2, 30.2), (-79.8, 30.8)])
    good = box(-79.8, 30.2, -79.2, 30.8)
    path = _file(
        tmp_path,
        [good, bowtie, LineString([(-79.5, 30.5), (-78.5, 30.5)]), box(-10.0, 30.2, -9.0, 30.8), good],
        ["twice", "crossed", "line", "far", "twice"],
    )

    with pytest.raises(ConfigurationError) as caught:
        _read(path)

    assert [problem.where for problem in caught.value.problems] == [
        "features.name",
        "features.feature[crossed]",
        "features.feature[line]",
        "features.feature[far]",
    ]
    assert len(str(caught.value).splitlines()) == 4
    assert "Self-intersection" in str(caught.value)


@pytest.mark.parametrize(
    ("shape", "name", "crs", "cells", "message"),
    [
        (_CELL_A, None, "EPSG:4326", "shares_ground", "the name is empty"),
        (Point(-79.5, 30.5), "p", "EPSG:4326", "shares_ground", "the shape has no area"),
        (Polygon([(-79.5, 30.5), (-79.2, 30.5), (-79.0, 30.5)]), "flat", "EPSG:4326", "holds_point", "has no area"),
        (Polygon([(-100.0, 30.0), (85.0, 30.0), (85.0, 31.0)]), "wide", "EPSG:4326", "shares_ground", "180 degrees"),
        (Point(-10.0, 30.5), "out", "EPSG:4326", "holds_point", "needs no cell"),
        (box(-81.0, 30.0, -80.0, 31.0), "beside", "EPSG:4326", "shares_ground", "needs no cell"),
    ],
)
def test_each_fault_is_refused(tmp_path: Path, shape, name, crs, cells, message):
    (problem,) = _problems(_file(tmp_path, [shape], [name], crs=crs), cells=cells)
    assert message in problem.message


def test_a_file_without_a_coordinate_system_or_the_name_column(tmp_path: Path):
    path = tmp_path / "features.shp"
    geopandas.GeoDataFrame({"other": ["a"]}, geometry=[_CELL_A]).to_file(path)

    assert [problem.where for problem in _problems(path)] == ["features.crs", "features.name_column"]


@pytest.mark.parametrize("centre", [-79.1, -79.0], ids=["inside-a", "on-the-border"])
def test_a_feature_over_two_cells_and_a_region_of_one(tmp_path: Path, centre: float):
    path = _file(tmp_path, [box(centre - 0.4, 30.2, centre + 0.4, 30.8)], ["a-and-b"])
    point_cell = _CELL_A if centre < -79.0 else box(-79.0, 30.0, -78.0, 31.0)

    assert _read(path, cells="holds_point", region=point_cell).names == ("a-and-b",)
    (problem,) = _problems(path, cells="shares_ground", region=point_cell)
    assert "does not hold 1" in problem.message
    assert _read(path, region=box(-80.0, 30.0, -78.0, 31.0)).names == ("a-and-b",)


def test_ground_beyond_the_grid_and_a_touched_border_need_no_cell(tmp_path: Path):
    path = _file(tmp_path, [box(-80.5, 30.0, -79.0, 31.0)], ["edge"])

    assert _read(path, region=_CELL_A).names == ("edge",)


def test_a_projected_grid_needs_the_cells_the_shape_shares_ground_with(tmp_path: Path):
    grid = Grid("EPSG:32617", (500_000.0, 504_000.0), (3_400_000.0, 3_404_000.0), 4, 4)
    shape = box(500_000.0, 3_400_000.0, 501_000.0, 3_401_000.0)
    path = _file(tmp_path, [shape], ["one-cell"], crs="EPSG:32617")

    assert _read(path, grid=grid, region=shape).names == ("one-cell",)
    (problem,) = _problems(path, grid=grid, region=box(501_000.0, 3_400_000.0, 502_000.0, 3_401_000.0))
    assert problem.value == [(0, 0)]


def test_check_features_names_each_fault_called_alone():
    bowtie = Polygon([(-79.8, 30.2), (-79.2, 30.8), (-79.2, 30.2), (-79.8, 30.8)])
    wide = Polygon([(-100.0, 30.0), (85.0, 30.0), (85.0, 31.0)])
    good = box(-79.8, 30.2, -79.2, 30.8)

    with pytest.raises(ConfigurationError) as caught:
        check_features(
            ["twice", "", "crossed", "wide", "far", "twice"],
            [good, good, bowtie, wide, box(-10.0, 30.2, -9.0, 30.8), good],
            "EPSG:4326",
            "shares_ground",
            _GRID,
        )

    assert [(problem.where, problem.message.split(";")[0]) for problem in caught.value.problems] == [
        ("features.feature[1]", "the name is empty"),
        ("features.name", "the name occurs 2 times, at features [0, 5]"),
        ("features.feature[crossed]", "the outline crosses itself"),
        ("features.feature[wide]", "an edge spans 180 degrees or more"),
        ("features.feature[far]", "the feature needs no cell of the grid"),
    ]
    assert check_features(["one"], [good], "EPSG:4326", "shares_ground", _GRID)[0].equals(good)


def test_check_features_names_a_cell_the_region_lacks():
    with pytest.raises(ConfigurationError, match="does not hold 1"):
        check_features(["b"], [box(-79.4, 30.2, -78.6, 30.8)], "EPSG:4326", "shares_ground", _GRID, _CELL_A)


def test_a_projected_file_is_checked_on_the_cells_of_its_shapes_in_degrees(tmp_path: Path):
    forward = Transformer.from_crs("EPSG:4326", "EPSG:32617", always_xy=True)
    x, y = forward.transform([-79.4, -78.6, -78.6, -79.4], [30.2, 30.2, 30.8, 30.8])
    path = _file(tmp_path, [Polygon(zip(x, y, strict=True))], ["a-and-b"], crs="EPSG:32617")

    features = _read(path)
    columns, rows = cells_sharing_ground(features.shapes[0], "EPSG:4326", _GRID)
    (problem,) = _problems(path, region=_CELL_A)

    assert list(zip(columns.tolist(), rows.tolist(), strict=True)) == [(0, 0), (1, 0)]
    assert problem.value == [(1, 0)]


def test_a_feature_across_the_cut_of_a_global_grid_needs_the_cells_of_both_sides():
    globe = Grid("EPSG:4326", (-180.0, 180.0), (-90.0, 90.0), 360, 180)

    columns, rows = cells_sharing_ground(box(179.5, 10.2, 180.5, 10.8), "EPSG:4326", globe)

    assert (columns.tolist(), rows.tolist()) == ([0, 359], [100, 100])
