"""Table of new code for the query system.

Each entry takes the built inputs of one case and returns the named outputs of its item. ``bounds``
is the four numbers of the new rectangle from ``query.region`` rounded to 1e-9 degree, and
``clipped`` the input grid cut by the legacy rule (the coordinate lies in the rectangle) applied to
the new rectangle. The column that names the gages is no constant of the package: a project states
it, so its entry states the legacy name as a project would and reads a gage file that has that column.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import geopandas
import numpy as np
import shapely

from hydro_fetch.equivalence.red_on_arrival import entry
from hydro_fetch.product.grid import Grid
from hydro_fetch.query import region as query_region

CLIP_OTHER = "_old_code_to_refactor/hpc/__utils.py:94-104"
CLIP_DOMAIN = "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py:208-214"

OPTIONS = "_old_code_to_refactor/hpc/__utils.py:19-34"
GAGE_BOUNDS = "_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py:39-52"

DECIMALS = 9


def _rectangle(frame, grid, buffer):
    location = query_region.location_from(frame, "polygon", "equivalence-case")
    return query_region.region_on(location, buffer, grid).rectangle


def _bounds(rectangle):
    return np.array([round(value, DECIMALS) for value in rectangle], dtype="float64")


def _clipped(dataset, rectangle):
    min_lon, min_lat, max_lon, max_lat = rectangle
    inside = (
        (dataset.latitude >= min_lat)
        & (dataset.latitude <= max_lat)
        & (dataset.longitude >= min_lon)
        & (dataset.longitude <= max_lon)
    )
    return dataset.where(inside, drop=True).rainrate


@entry(CLIP_OTHER)
def _clip_other(inputs):
    rectangle = _rectangle(inputs["frame"], inputs["grid"], None)
    return {
        "bounds": _bounds(rectangle),
        "clipped": _clipped(inputs["dataset"], rectangle),
    }


@entry(CLIP_DOMAIN)
def _clip_domain(inputs):
    rectangle = _rectangle(inputs["frame"], inputs["grid"], query_region.Buffer(0.2, "degrees"))
    return {
        "bounds": _bounds(rectangle),
        "clipped": _clipped(inputs["dataset"], rectangle),
    }


@entry(OPTIONS, lines=((26, 27),))
def _gage_name_column(inputs):
    name_column = "MONITORING"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "gages.geojson"
        geopandas.GeoDataFrame(
            {name_column: ["gage"]}, geometry=[shapely.Point(-76.33, 36.85)], crs="EPSG:4326"
        ).to_file(path, driver="GeoJSON")
        grid = Grid(crs="EPSG:4326", x=(-77.0, -76.0), y=(36.0, 37.0), nx=100, ny=100)
        # Refuses a file without the stated column.
        query_region.read_features(
            path, name_column, "the gage network", "holds_point", grid, shapely.box(-77.0, 36.0, -76.0, 37.0)
        )
    return {"gage_id_attribute_in_shapefile": np.str_(name_column)}


@entry(GAGE_BOUNDS, lines=((50, 51),))
def _gage_bounds(inputs):
    location = query_region.read_location(inputs["shp_gages"], "points")
    # The cells of the MRMS grid; the rectangle is the grown bounds, not snapped to cells.
    grid = Grid(crs="EPSG:4326", x=(-130.0, -60.0), y=(20.0, 55.0), nx=7000, ny=3500)
    rectangle = query_region.region_on(location, query_region.Buffer(2.5, "km"), grid).rectangle
    return {"bounds": _bounds(rectangle)}
