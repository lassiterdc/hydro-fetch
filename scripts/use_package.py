"""Use an installed `hydro_fetch`: read its data files, write a small product and read it back.

`check_package.py` runs this with the Python of a new environment, in a folder outside the
checkout. The product is written into that folder.
"""

from __future__ import annotations

import pkgutil
import sys
from importlib import import_module
from pathlib import Path

import numpy as np
import xarray as xr

import hydro_fetch
from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, RunContext, emit
from hydro_fetch.product.identity import MethodStep, reconstruct_identity
from hydro_fetch.product.options import load_registry
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.result import load_result_form

SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
PHYSICAL = {
    "units": "mm/h",
    "quantity_kind": "rate",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}
STEP = MethodStep("delivery_form", "registered", produces=("rain",))


def main() -> None:
    if not Path(hydro_fetch.__file__).is_relative_to(sys.prefix):
        sys.exit(f"hydro_fetch was not imported from this environment but from {hydro_fetch.__file__}")
    for module in pkgutil.walk_packages(hydro_fetch.__path__, "hydro_fetch."):
        import_module(module.name)
    load_profile()
    load_registry()
    load_result_form()

    values = np.array([0.0, 1.25, 7.5], dtype="float32")
    xr.Dataset({"rain": ("x", values)}).to_netcdf("parent.nc")
    for format in ("netcdf", "zarr"):
        data = xr.Dataset({"rain": ("x", values)})
        artifact = Artifact(data, Path(format).resolve(), "grid", format, SPAN, SPAN, ["rain"], physical=PHYSICAL)
        path = emit(
            artifact,
            origin=FromParents([ParentArtifact("parent.nc")], [STEP], {}),
            run_context=RunContext(hydro_fetch.__version__, "package check"),
        )
        with open_artifact(path) as read:
            if not np.array_equal(read["rain"].values, values):
                sys.exit(f"{format}: read back {read['rain'].values} for {values}")
        steps = [(step.decision, step.option) for step in reconstruct_identity(path).steps]
        if steps != [(STEP.decision, STEP.option)]:
            sys.exit(f"{format}: read back the identity {steps}")


if __name__ == "__main__":
    main()
