"""Review of the maps: the check before retrieval agrees with the map, and the steps along an edge suffice."""

from __future__ import annotations

import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import Polygon

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Features, check_features
from hydro_fetch.reduction.ground import ground
from hydro_fetch.reduction.maps import area_mean

_POLAR = Grid("EPSG:3413", (-200_000.0, 200_000.0), (-200_000.0, 200_000.0), 100, 100)
_UTM = Grid("EPSG:32617", (400_000.0, 420_000.0), (4_070_000.0, 4_090_000.0), 20, 20)


def test_a_feature_from_pole_to_pole_on_a_polar_grid_is_refused_or_mapped_by_both():
    shape = Polygon([(-50.0, -90.0), (-40.0, -90.0), (-40.0, 90.0), (-50.0, 90.0)])
    features = Features(("strip",), (shape,), "EPSG:4326", "the test", "digest")
    try:
        check_features(features.names, features.shapes, "EPSG:4326", "shares_ground", _POLAR)
    except ConfigurationError:
        with pytest.raises(ConfigurationError):
            area_mean(features, _POLAR)
        return
    weights = area_mean(features, _POLAR).weight
    assert weights.size and 0.0 < weights.sum() <= 1.0 + 1e-9


@pytest.mark.parametrize(
    ("grid", "corners"),
    [
        (_UTM, [(405_100.0, 4_075_100.0), (408_900.0, 4_075_300.0), (406_000.0, 4_078_700.0)]),
        (_POLAR, [(-5_000.0, -3_000.0), (7_000.0, -2_000.0), (1_000.0, 8_000.0)]),
    ],
    ids=["projected", "near-the-pole"],
)
def test_the_steps_along_an_edge_suffice_on_a_projected_grid(grid: Grid, corners):
    inverse = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    own = Polygon(corners)
    degrees = Polygon(zip(*inverse.transform(*zip(*corners, strict=True)), strict=True))
    for shape, crs, step in ((own, grid.crs, 1.0), (degrees, "EPSG:4326", 0.001)):
        plain, finer = ground(shape, crs, grid), ground(shapely.segmentize(shape, step), crs, grid)
        assert plain.columns.tolist() == finer.columns.tolist()
        assert plain.parts / plain.whole == pytest.approx(finer.parts / finer.whole, abs=1e-7)
