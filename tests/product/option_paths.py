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


MODULE_SOURCE = "def option(data):\n    return data * 2, {}\n"

# Decision name -> its public path.
PATHS: Mapping[str, OptionPath | ResultPath] = MappingProxyType(
    {decision: OptionPath(MODULE_SOURCE, _run_change(decision)) for decision in CHANGE_DECISIONS}
)
