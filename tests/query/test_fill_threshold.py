"""The shapes and later requests of the fill-threshold probe, with each recorded answer worked out again.

The probe is `dev/clip_fill_threshold/` in the estate. A later request lies inside a stored area when
every cell it touches is a stored cell.
"""

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import shape

from hydro_fetch.product.grid import Grid
from hydro_fetch.query.extent import resolve_extent
from hydro_fetch.query.region import location_from, region_on

GRID = Grid("EPSG:4326", x=(-130.0, -60.0), y=(20.0, 55.0), nx=7000, ny=3500)
REGIONS = json.loads((Path(__file__).parent / "fill_threshold_requests.json").read_text(encoding="utf-8"))["regions"]


def _window(bounds):
    west, south, east, north = bounds
    return (
        int(np.floor((west + 130.0) / 0.01 + 1e-6)),
        int(np.ceil((east + 130.0) / 0.01 - 1e-6)),
        int(np.floor((55.0 - north) / 0.01 + 1e-6)),
        int(np.ceil((55.0 - south) / 0.01 - 1e-6)),
    )


def _cells(geometry, window):
    c0, c1, r0, r1 = window
    transform = from_origin(-130.0 + c0 * 0.01, 55.0 - r0 * 0.01, 0.01, 0.01)
    return rasterize([geometry], out_shape=(r1 - r0, c1 - c0), transform=transform, all_touched=True) == 1


@pytest.mark.parametrize("stored", REGIONS, ids=[item["region"] for item in REGIONS])
def test_each_later_request_lies_in_the_stored_areas_as_recorded(stored):
    frame = gpd.GeoDataFrame(geometry=[shape(stored["shape"])], crs="EPSG:4326")
    region = region_on(location_from(frame, "polygon", "0" * 64), None, GRID)
    window = _window(region.rectangle)
    mask = _cells(region.geometry, window)

    for request in stored["requests"]:
        geometry = shape(request["geometry"])
        need_window = _window(geometry.bounds)
        within = (
            need_window[0] >= window[0]
            and need_window[1] <= window[1]
            and need_window[2] >= window[2]
            and need_window[3] <= window[3]
        )
        need = _cells(geometry, window)
        assert bool(within and not (need & ~mask).any()) is request["in_shape"], request["name"]
        assert bool(within) is request["in_rectangle"], request["name"]


def test_the_fills_span_both_sides_of_the_threshold():
    fills = []
    for stored in REGIONS:
        frame = gpd.GeoDataFrame(geometry=[shape(stored["shape"])], crs="EPSG:4326")
        region = region_on(location_from(frame, "polygon", "0" * 64), None, GRID)
        fills.append(resolve_extent(None, region, GRID).fill)

    assert min(fills) <= 0.25 and max(fills) >= 0.85
