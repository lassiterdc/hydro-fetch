"""The public path of every registered decision, for the add-without-edit test.

A decision listed in ``src/hydro_fetch/product/options.yaml`` needs one entry in ``PATHS``; the test
fails for a decision that has none. The test adds a made-up option to the decision in a copy of the
package and selects it through this path, so the code between the selection and the option is the
package's own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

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


# Decision name -> its public path. No decision is registered yet.
PATHS: Mapping[str, OptionPath] = MappingProxyType({})
