"""The public path of every registered decision, for the add-without-edit test.

A decision listed in ``src/hydro_fetch/product/options.yaml`` needs one entry in ``PATHS``; the test
fails for a decision that has none. The test adds a made-up option to the decision in a copy of the
package and selects it through this path, so the code between the selection and the option is the
package's own. A decision whose options give a result takes a ``ResultPath``, which reaches the
result option through ``check_products`` rather than by emitting a product.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import xarray as xr

    from hydro_fetch.product.identity import MethodStep


@dataclass(frozen=True)
class OptionPath:
    """How the test adds an option to one decision and runs it.

    `module_source` is the text of a new module whose function `option` implements the decision's
    interface. `run` calls the owning system's public function with the option named `selection`
    and returns the gridded result, with the step that function reports, naming what it produced.
    `run` is called in the process that imports the copy, so import the package inside it.
    """

    module_source: str
    run: Callable[[str], tuple[xr.Dataset, MethodStep]]


@dataclass(frozen=True)
class ResultPath:
    """How the test adds an option that gives a result to one decision and runs it.

    `module_source` is the text of a new module whose function `option` implements the decision's
    interface. `run` calls the owning system's public function with the option named `selection`,
    checks plain product facts against it and returns whether they fit, with the step that
    function reports. Nothing is emitted, so `run` is called in the process that imports the copy.
    """

    module_source: str
    run: Callable[[str], tuple[bool, MethodStep]]


CHANGE_DECISIONS = (
    "delivery_form",
    "delivery_missing_inside",
    "delivery_missing_ends",
    "delivery_units",
    "delivery_clock",
    "delivery_stamps",
    "delivery_names",
)


def _series() -> Any:
    import numpy as np
    import xarray as xr

    times = np.array(["2026-01-01T00:00", "2026-01-01T01:00"], dtype="datetime64[ns]")
    values = np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float64")
    return xr.Dataset(
        {"stage": (("time", "feature"), values, {"units": "mm"})},
        coords={"time": times, "feature": ["a", "b"]},
    )


def _run_change(decision: str) -> Callable[[str], tuple[Any, Any]]:
    def run(selection: str) -> tuple[Any, Any]:
        from hydro_fetch.delivery.changes import apply

        return apply(_series(), decision, selection)

    return run


def _run_step(decision: str) -> Callable[[str], tuple[Any, Any]]:
    def run(selection: str) -> tuple[Any, Any]:
        from dataclasses import replace
        from datetime import date

        from hydro_fetch.product.options import resolve
        from hydro_fetch.resampling.aggregate import apply
        from hydro_fetch.resampling.share import Sampled

        values = _series()["stage"]
        given = Sampled(values, None, None, "amount", "mm", "PT1H", "interval_start")
        step = resolve(decision, selection)
        out = apply(given, step, (date(2026, 1, 1), date(2026, 1, 1)))
        return out.values.to_dataset(name="stage"), replace(step, produces=("stage",))

    return run


def _run_grid_step(selection: str) -> tuple[Any, Any]:
    from dataclasses import replace

    import numpy as np
    import xarray as xr

    from hydro_fetch.product.grid import Grid
    from hydro_fetch.product.options import resolve
    from hydro_fetch.resampling.align import Axis, align
    from hydro_fetch.resampling.share import Sampled

    grid = Grid("EPSG:4326", (0, 2), (0, 2), 2, 2)
    stamps = _series()["time"].values
    values = xr.DataArray(
        np.array([[[1.0, 2.0], [3.0, 4.0]]] * 2),
        coords={"time": stamps, "y": [1.5, 0.5], "x": [0.5, 1.5]},
        dims=("time", "y", "x"),
    )
    given = Sampled(values, None, None, "amount", "mm", "PT1H", "interval_start", grid=grid)
    settings = {"smallest_share": 0.5} if selection == "average" else {}
    step = resolve("spatial_method", selection, settings)
    out = align(given, Axis(grid, stamps, "PT1H", "interval_start"), method=step, smallest_share=0.0)
    return out.values.to_dataset(name="stage"), replace(step, produces=("stage",))


def _run_join(selection: str) -> tuple[Any, Any]:
    from dataclasses import replace

    from hydro_fetch.normalization.repeats import join

    series = _series()
    out, step = join(series.isel(time=[0, 0, 1]), selection)
    return out, replace(step, produces=("stage",))


def _run_cell_to_feature(selection: str) -> tuple[Any, Any]:
    from dataclasses import replace

    import xarray as xr
    from shapely.geometry import box

    from hydro_fetch.product.grid import Grid
    from hydro_fetch.product.options import implementation, resolve
    from hydro_fetch.query.region import Features

    grid = Grid("EPSG:4326", (0, 2), (0, 2), 2, 2)
    features = Features(("a",), (box(0.25, 0.25, 0.75, 0.75),), "EPSG:4326", "the test", "digest")
    settings = {} if selection == "made_up" else {"smallest_share": 0.5}
    step = resolve("cell_to_feature", selection, settings)
    made = implementation(step)(features, grid, **step.settings)
    out = xr.Dataset({"stage": (("map_entry",), made.weight, {"units": "mm"})})
    return out, replace(step, produces=("stage",))


MAP_MODULE_SOURCE = (
    "from hydro_fetch.reduction.maps import one_cell\n\n\n"
    "def option(features, grid, **settings):\n    return one_cell(features, grid, **settings)\n"
)

MODULE_SOURCE = "def option(data):\n    return data * 2, {}\n"
PAIR_MODULE_SOURCE = "def option(first, second):\n    return first\n"
STEP_MODULE_SOURCE = "from dataclasses import replace\n\n\ndef option(given, wanted):\n    return replace(given, values=given.values * 2)\n"
STEP_DECISIONS = ("instant_rate_period", "temporal_reducer", "time_axis")

# Decision name -> its public path.
PATHS: Mapping[str, OptionPath | ResultPath] = MappingProxyType(
    {decision: OptionPath(MODULE_SOURCE, _run_change(decision)) for decision in CHANGE_DECISIONS}
    | {decision: OptionPath(STEP_MODULE_SOURCE, _run_step(decision)) for decision in STEP_DECISIONS}
    | {"spatial_method": OptionPath(STEP_MODULE_SOURCE, _run_grid_step)}
    | {"duplicate_records": OptionPath(PAIR_MODULE_SOURCE, _run_join)}
    | {"cell_to_feature": OptionPath(MAP_MODULE_SOURCE, _run_cell_to_feature)}
)
