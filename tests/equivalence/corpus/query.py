"""Equivalence tests of the query rows (chunk C3): clipping a grid to another extent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.equivalence.reference_values import Expected

ROOT = Path(__file__).resolve().parents[3]

UTILS = "_old_code_to_refactor/hpc/__utils.py"
DA2 = "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py"

CLIP_OTHER = f"{UTILS}:94-104"
CLIP_DOMAIN = f"{DA2}:208-214"


def _evidence(path: str, first: int, last: int, capability: str, operation_class: str) -> Evidence:
    return Evidence(
        path=path,
        start_line=first,
        end_line=last,
        segment_digest=label(RULE, cut_range(ROOT, path, first, last)),
        extraction_method="lifted",
        operation_class=operation_class,
        rejected_arms=RejectedArms(capability),
        reference_value=None,
        known_limits=(),
    )


def _clip_other_values():
    return {
        "clip_latitude": np.array([30.0, 31.0, 32.0, 33.0], dtype="float64"),
        "clip_longitude": np.array([260.0, 261.0, 262.0, 263.0], dtype="float64"),
        "clip_rainrate": np.arange(16.0, dtype="float64").reshape(4, 4),
        "target_latitude": np.array([30.5, 31.5], dtype="float64"),
        "target_longitude": np.array([260.5, 261.5], dtype="float64"),
    }


def _build_clip_other(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import xarray as xr

    clip = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), values["clip_rainrate"])},
        coords={"latitude": values["clip_latitude"], "longitude": values["clip_longitude"]},
    )
    target = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), np.zeros((2, 2), dtype="float64"))},
        coords={"latitude": values["target_latitude"], "longitude": values["target_longitude"]},
    )
    return {"clip": clip, "target": target}


@lift(CLIP_OTHER, cases={"default": Case(values=_clip_other_values, build=_build_clip_other)})
def _prepare_clip_other(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_clip_other(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["clip_ds_to_another_ds"](loaded["clip"], loaded["target"])
    return {"clipped": result.rainrate}


test_clip_to_another_dataset = equivalence(
    _evidence(UTILS, 94, 104, "clip a grid to another grid", "resampling"),
    declaration=_prepare_clip_other,
    new=red.new_side(CLIP_OTHER),
    licences={},
)(_pick_clip_other)


def _clip_domain_values():
    return {
        "latitude": np.array([28.0, 29.0, 30.0, 31.0, 32.0], dtype="float64"),
        "longitude": np.array([278.0, 279.0, 280.0, 281.0, 282.0], dtype="float64"),
        "rainrate": np.arange(25.0, dtype="float64").reshape(5, 5),
        "bounds": np.array([-80.0, 29.0, -79.0, 31.0], dtype="float64"),
    }


def _build_clip_domain(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import geopandas as gp
    import shapely.geometry
    import xarray as xr

    dataset = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), values["rainrate"])},
        coords={"latitude": values["latitude"], "longitude": values["longitude"]},
    )
    min_lon, min_lat, max_lon, max_lat = (float(number) for number in values["bounds"])
    frame = gp.GeoDataFrame(
        {"name": ["transposition_domain"]},
        geometry=[shapely.geometry.box(min_lon, min_lat, max_lon, max_lat)],
        crs="epsg:4326",
    )
    return {"ds": dataset, "gdf": frame}


@lift(CLIP_DOMAIN, cases={"default": Case(values=_clip_domain_values, build=_build_clip_domain)})
def _prepare_clip_domain(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_clip_domain(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["clip_ds_to_transposition_domain"](loaded["ds"], loaded["gdf"])
    return {"clipped": result.rainrate}


test_clip_to_transposition_domain = equivalence(
    _evidence(DA2, 208, 214, "clip a grid to the transposition domain", "resampling"),
    declaration=_prepare_clip_domain,
    new=red.new_side(CLIP_DOMAIN),
    licences={},
)(_pick_clip_domain)


EXPECTED: list[Expected] = [
    Expected(_prepare_clip_other, _pick_clip_other, "default", side) for side in ("old", "today")
] + [Expected(_prepare_clip_domain, _pick_clip_domain, "default", side) for side in ("old", "today")]
