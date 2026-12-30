"""Equivalence tests of the query rows: clipping a grid to another extent (chunk K1, DR-15).

Each legacy function clips a grid and never returns its bounds, so the grid it reads is a small
recorder that notes the number each ``>=`` and ``<=`` compares its coordinates with. The picker
returns those four numbers as ``bounds`` and the clipped grid as ``clipped``. The new side takes
``bounds`` from ``hydro_fetch.query.region`` and applies the legacy rule (the coordinate lies in
the rectangle) to that new rectangle for ``clipped``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import Clean
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.licence import Exact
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


# ---- hpc/__utils.py:94-104 -- clip_ds_to_another_ds ----


def _clip_other_values():
    return {
        "clip_latitude": np.array([30.0, 31.0, 32.0, 33.0], dtype="float64"),
        "clip_longitude": np.array([260.0, 261.0, 262.0, 263.0], dtype="float64"),
        "clip_rainrate": np.arange(16.0, dtype="float64").reshape(4, 4),
        "target_latitude": np.array([30.5, 31.5], dtype="float64"),
        "target_longitude": np.array([260.5, 261.5], dtype="float64"),
    }


def _clip_other_uneven_values():
    return {
        "clip_latitude": np.array([30.0, 31.0, 32.0, 33.0], dtype="float64"),
        "clip_longitude": np.array([260.0, 261.0, 262.0, 263.0], dtype="float64"),
        "clip_rainrate": np.arange(16.0, dtype="float64").reshape(4, 4),
        "target_latitude": np.array([30.1234567, 32.7654321], dtype="float64"),
        "target_longitude": np.array([259.6234567, 261.7654321], dtype="float64"),
    }


def _build_clip_other(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import geopandas as gp
    import numpy as np
    import shapely.geometry
    import xarray as xr

    from hydro_fetch.product.grid import Grid

    class _Recorder:
        def __init__(self, dataset):
            self.dataset = dataset
            self.notes = {}

        def _axis(self, name):
            dataset = self.dataset
            notes = self.notes

            class _Axis:
                def __ge__(self, other):
                    notes[(name, ">=")] = float(other)
                    return dataset[name] >= other

                def __le__(self, other):
                    notes[(name, "<=")] = float(other)
                    return dataset[name] <= other

            return _Axis()

        def __getitem__(self, name):
            return self._axis(name)

        def __getattr__(self, name):
            if name in ("latitude", "longitude"):
                return self._axis(name)
            raise AttributeError(name)

        def where(self, *args, **kwargs):
            return self.dataset.where(*args, **kwargs)

    clip_dataset = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), values["clip_rainrate"])},
        coords={"latitude": values["clip_latitude"], "longitude": values["clip_longitude"]},
    )
    target = xr.Dataset(
        {
            "rainrate": (
                ("latitude", "longitude"),
                np.zeros(
                    (len(values["target_latitude"]), len(values["target_longitude"])),
                    dtype="float64",
                ),
            )
        },
        coords={"latitude": values["target_latitude"], "longitude": values["target_longitude"]},
    )
    target_latitude = np.asarray(values["target_latitude"], dtype="float64")
    target_longitude = np.asarray(values["target_longitude"], dtype="float64")
    frame = gp.GeoDataFrame(
        {"name": ["target"]},
        geometry=[
            shapely.geometry.box(
                float(target_longitude.min()),
                float(target_latitude.min()),
                float(target_longitude.max()),
                float(target_latitude.max()),
            )
        ],
        crs="epsg:4326",
    )
    clip_latitude = np.asarray(values["clip_latitude"], dtype="float64")
    clip_longitude = np.asarray(values["clip_longitude"], dtype="float64")
    step_x = float(clip_longitude[1] - clip_longitude[0]) if len(clip_longitude) > 1 else 1.0
    step_y = float(clip_latitude[1] - clip_latitude[0]) if len(clip_latitude) > 1 else 1.0
    grid = Grid(
        crs="EPSG:4326",
        x=(float(clip_longitude.min() - step_x / 2.0), float(clip_longitude.max() + step_x / 2.0)),
        y=(float(clip_latitude.min() - step_y / 2.0), float(clip_latitude.max() + step_y / 2.0)),
        nx=len(clip_longitude),
        ny=len(clip_latitude),
    )
    return {
        "clip": _Recorder(clip_dataset),
        "target": target,
        "dataset": clip_dataset,
        "frame": frame,
        "grid": grid,
    }


@lift(
    CLIP_OTHER,
    cases={
        "default": Case(values=_clip_other_values, build=_build_clip_other),
        "uneven": Case(values=_clip_other_uneven_values, build=_build_clip_other),
    },
)
def _prepare_clip_other(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_clip_other(namespace):
    import builtins

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["clip_ds_to_another_ds"](loaded["clip"], loaded["target"])
    notes = loaded["clip"].notes
    return {
        "bounds": np.array(
            [
                round(notes[("longitude", ">=")], 9),
                round(notes[("latitude", ">=")], 9),
                round(notes[("longitude", "<=")], 9),
                round(notes[("latitude", "<=")], 9),
            ],
            dtype="float64",
        ),
        "clipped": result.rainrate,
    }


test_clip_to_another_dataset = equivalence(
    _evidence(UTILS, 94, 104, "clip a grid to another grid", "resampling"),
    declaration=_prepare_clip_other,
    new=red.new_side(CLIP_OTHER),
    case="default",
    licences={"bounds": Exact(), "clipped": Exact()},
)(_pick_clip_other)


test_clip_to_another_dataset_uneven = equivalence(
    _evidence(UTILS, 94, 104, "clip a grid to another grid", "resampling"),
    declaration=_prepare_clip_other,
    new=red.new_side(CLIP_OTHER),
    case="uneven",
    licences={"bounds": Exact(), "clipped": Exact()},
)(_pick_clip_other)


# ---- hpc/_da2_resampling_to_same_tstep.py:208-214 -- clip_ds_to_transposition_domain ----


def _clip_domain_values():
    return {
        "latitude": np.array([28.0, 29.0, 30.0, 31.0, 32.0], dtype="float64"),
        "longitude": np.array([278.0, 279.0, 280.0, 281.0, 282.0], dtype="float64"),
        "rainrate": np.arange(25.0, dtype="float64").reshape(5, 5),
        "bounds": np.array([-80.0, 29.0, -79.0, 31.0], dtype="float64"),
        "other_bounds": None,
    }


def _clip_domain_uneven_values():
    return {
        "latitude": np.array([28.0, 29.0, 30.0, 31.0, 32.0], dtype="float64"),
        "longitude": np.array([278.0, 279.0, 280.0, 281.0, 282.0], dtype="float64"),
        "rainrate": np.arange(25.0, dtype="float64").reshape(5, 5),
        "bounds": np.array([-80.1234567, 29.1234567, -78.7654321, 31.7654321], dtype="float64"),
        "other_bounds": None,
    }


def _clip_domain_two_shapes_values():
    return {
        "latitude": np.array([28.0, 29.0, 30.0, 31.0, 32.0], dtype="float64"),
        "longitude": np.array([278.0, 279.0, 280.0, 281.0, 282.0], dtype="float64"),
        "rainrate": np.arange(25.0, dtype="float64").reshape(5, 5),
        "bounds": np.array([-80.0, 29.0, -79.0, 31.0], dtype="float64"),
        "other_bounds": np.array([-78.0, 30.0, -77.0, 32.0], dtype="float64"),
    }


def _clip_domain_east_longitudes_values():
    return {
        "latitude": np.array([28.0, 29.0, 30.0, 31.0, 32.0], dtype="float64"),
        "longitude": np.array([278.0, 279.0, 280.0, 281.0, 282.0], dtype="float64"),
        "rainrate": np.arange(25.0, dtype="float64").reshape(5, 5),
        "bounds": np.array([280.0, 29.0, 281.0, 31.0], dtype="float64"),
        "other_bounds": None,
    }


def _build_clip_domain(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import geopandas as gp
    import numpy as np
    import shapely.geometry
    import xarray as xr

    from hydro_fetch.product.grid import Grid

    class _Recorder:
        def __init__(self, dataset):
            self.dataset = dataset
            self.notes = {}

        def _axis(self, name):
            dataset = self.dataset
            notes = self.notes

            class _Axis:
                def __ge__(self, other):
                    notes[(name, ">=")] = float(other)
                    return dataset[name] >= other

                def __le__(self, other):
                    notes[(name, "<=")] = float(other)
                    return dataset[name] <= other

            return _Axis()

        def __getitem__(self, name):
            return self._axis(name)

        def __getattr__(self, name):
            if name in ("latitude", "longitude"):
                return self._axis(name)
            raise AttributeError(name)

        def where(self, *args, **kwargs):
            return self.dataset.where(*args, **kwargs)

    dataset = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), values["rainrate"])},
        coords={"latitude": values["latitude"], "longitude": values["longitude"]},
    )
    boxes = [values["bounds"]]
    if values.get("other_bounds") is not None:
        boxes.append(values["other_bounds"])
    geometries = []
    names = []
    for index, shape in enumerate(boxes):
        min_lon, min_lat, max_lon, max_lat = (float(value) for value in shape)
        geometries.append(shapely.geometry.box(min_lon, min_lat, max_lon, max_lat))
        names.append(f"shape_{index}")
    frame = gp.GeoDataFrame({"name": names}, geometry=geometries, crs="epsg:4326")
    latitude = np.asarray(values["latitude"], dtype="float64")
    longitude = np.asarray(values["longitude"], dtype="float64")
    step_x = float(longitude[1] - longitude[0]) if len(longitude) > 1 else 1.0
    step_y = float(latitude[1] - latitude[0]) if len(latitude) > 1 else 1.0
    grid = Grid(
        crs="EPSG:4326",
        x=(float(longitude.min() - step_x / 2.0), float(longitude.max() + step_x / 2.0)),
        y=(float(latitude.min() - step_y / 2.0), float(latitude.max() + step_y / 2.0)),
        nx=len(longitude),
        ny=len(latitude),
    )
    return {
        "ds": _Recorder(dataset),
        "gdf": frame,
        "dataset": dataset,
        "frame": frame,
        "grid": grid,
    }


@lift(
    CLIP_DOMAIN,
    cases={
        "default": Case(values=_clip_domain_values, build=_build_clip_domain),
        "uneven": Case(values=_clip_domain_uneven_values, build=_build_clip_domain),
        "two_shapes": Case(values=_clip_domain_two_shapes_values, build=_build_clip_domain),
        "east_longitudes": Case(values=_clip_domain_east_longitudes_values, build=_build_clip_domain),
    },
)
def _prepare_clip_domain(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_clip_domain(namespace):
    import builtins

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["clip_ds_to_transposition_domain"](loaded["ds"], loaded["gdf"])
    notes = loaded["ds"].notes
    return {
        "bounds": np.array(
            [
                round(notes[("longitude", ">=")], 9),
                round(notes[("latitude", ">=")], 9),
                round(notes[("longitude", "<=")], 9),
                round(notes[("latitude", "<=")], 9),
            ],
            dtype="float64",
        ),
        "clipped": result.rainrate,
    }


def _check_clipped(value: Any, latitude: Any, longitude: Any, data: Any) -> bool:
    import numpy as np
    import xarray as xr

    if not isinstance(value, xr.DataArray):
        return False
    return bool(
        value.name == "rainrate"
        and tuple(value.dims) == ("latitude", "longitude")
        and np.array_equal(value["latitude"].to_numpy(), np.asarray(latitude, dtype="float64"))
        and np.array_equal(value["longitude"].to_numpy(), np.asarray(longitude, dtype="float64"))
        and np.array_equal(value.to_numpy(), np.asarray(data, dtype="float64"))
    )


def _hand_domain_two_shapes(outputs):
    import numpy as np

    return bool(
        np.array_equal(outputs["bounds"], np.array([279.8, 28.8, 281.2, 31.2], dtype="float64"))
        and _check_clipped(
            outputs["clipped"],
            [29.0, 30.0, 31.0],
            [280.0, 281.0],
            [[7.0, 8.0], [12.0, 13.0], [17.0, 18.0]],
        )
    )


def _right_domain_two_shapes(output, value):
    import numpy as np

    if output == "bounds":
        return bool(np.array_equal(value, np.array([279.8, 28.8, 283.2, 32.2], dtype="float64")))
    if output == "clipped":
        return _check_clipped(
            value,
            [29.0, 30.0, 31.0, 32.0],
            [280.0, 281.0, 282.0],
            [[7.0, 8.0, 9.0], [12.0, 13.0, 14.0], [17.0, 18.0, 19.0], [22.0, 23.0, 24.0]],
        )
    return False


def _hand_domain_east_longitudes(outputs):
    import numpy as np

    clipped = outputs["clipped"]
    return bool(
        np.array_equal(outputs["bounds"], np.array([639.8, 28.8, 641.2, 31.2], dtype="float64"))
        and getattr(clipped, "shape", None) == (0, 0)
    )


def _right_domain_east_longitudes(output, value):
    import numpy as np

    if output == "bounds":
        return bool(np.array_equal(value, np.array([279.8, 28.8, 281.2, 31.2], dtype="float64")))
    if output == "clipped":
        return _check_clipped(
            value,
            [29.0, 30.0, 31.0],
            [280.0, 281.0],
            [[7.0, 8.0], [12.0, 13.0], [17.0, 18.0]],
        )
    return False


test_clip_to_transposition_domain = equivalence(
    _evidence(DA2, 208, 214, "clip a grid to the transposition domain", "resampling"),
    declaration=_prepare_clip_domain,
    new=red.new_side(CLIP_DOMAIN),
    case="default",
    licences={"bounds": Exact(), "clipped": Exact()},
)(_pick_clip_domain)


test_clip_to_transposition_domain_uneven = equivalence(
    _evidence(DA2, 208, 214, "clip a grid to the transposition domain", "resampling"),
    declaration=_prepare_clip_domain,
    new=red.new_side(CLIP_DOMAIN),
    case="uneven",
    licences={"bounds": Exact(), "clipped": Exact()},
)(_pick_clip_domain)


test_clip_to_transposition_domain_two_shapes = equivalence(
    _evidence(DA2, 208, 214, "clip a grid to the transposition domain", "resampling"),
    declaration=_prepare_clip_domain,
    new=red.new_side(CLIP_DOMAIN),
    case="two_shapes",
    licences={"bounds": Exact(), "clipped": Exact()},
    hand_worked=_hand_domain_two_shapes,
    right=_right_domain_two_shapes,
)(_pick_clip_domain)


test_clip_to_transposition_domain_east_longitudes = equivalence(
    _evidence(DA2, 208, 214, "clip a grid to the transposition domain", "resampling"),
    declaration=_prepare_clip_domain,
    new=red.new_side(CLIP_DOMAIN),
    case="east_longitudes",
    licences={"bounds": Exact(), "clipped": Exact()},
    hand_worked=_hand_domain_east_longitudes,
    right=_right_domain_east_longitudes,
)(_pick_clip_domain)


EXPECTED: list[Expected] = [
    Expected(_prepare_clip_other, _pick_clip_other, case, side)
    for case in ("default", "uneven")
    for side in ("old", "today")
] + [
    Expected(_prepare_clip_domain, _pick_clip_domain, case, side)
    for case in ("default", "uneven", "two_shapes", "east_longitudes")
    for side in ("old", "today")
]


def test_stored_values_are_valid():
    result = rv.check(ROOT, EXPECTED)
    assert isinstance(result, Clean), result
