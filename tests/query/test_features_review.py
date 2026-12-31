"""Review of the feature file reader: a shape without a position in degrees is a fault like the others."""

from __future__ import annotations

from pathlib import Path

import geopandas
import pytest
from shapely.geometry import Point, box
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import read_features

_GRID = Grid("EPSG:4326", (-80.0, -76.0), (30.0, 34.0), 4, 4)


@pytest.mark.parametrize(
    ("shape", "cells"),
    [(Point(1e30, 1e30), "holds_point"), (box(1e30, 1e30, 2e30, 2e30), "shares_ground")],
    ids=["point", "polygon"],
)
def test_a_shape_without_a_position_is_named_with_the_other_faults(tmp_path: Path, shape: BaseGeometry, cells: str):
    path = tmp_path / "features.gpkg"
    good = Point(500_000.0, 3_400_000.0).buffer(100.0)
    geopandas.GeoDataFrame(
        {"name": ["twice", "lost", "twice"]}, geometry=[good, shape, good], crs="EPSG:32617"
    ).to_file(path)

    with pytest.raises(ConfigurationError) as caught:
        read_features(path, "name", "the model", cells, _GRID, box(-82.0, 28.0, -76.0, 34.0))

    where = [problem.where for problem in caught.value.problems]
    assert "features.name" in where
    assert "features.feature[lost]" in where
