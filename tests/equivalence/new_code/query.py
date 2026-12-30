"""Table of new code for the query system (DR-15).

Each entry takes the built inputs of one case and returns the two outputs of its item: ``bounds``,
the four numbers of the new rectangle from ``query.region`` rounded to 1e-9 degree; and ``clipped``,
the input grid cut by the legacy rule (the coordinate lies in the rectangle) applied to the new
rectangle.
"""

from __future__ import annotations

import numpy as np

from hydro_fetch.equivalence.red_on_arrival import entry
from hydro_fetch.query import region as query_region

CLIP_OTHER = "_old_code_to_refactor/hpc/__utils.py:94-104"
CLIP_DOMAIN = "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py:208-214"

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
