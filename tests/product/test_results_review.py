"""Review of the form of a result: what the record keeps of the products a result read."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.emit import Artifact, EmitError, FromRequest, ProductFiles, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.projection import open_file
from hydro_fetch.product.record import Retrieval
from tests.product.test_results import PHYSICAL, RUN, registry, root_field, write_result  # noqa: F401


def _day(directory: Path, number: int) -> Path:
    """Write the product file of one retrieved day."""
    day = f"2026-01-0{number}"
    retrieval = Retrieval(
        f"https://example.org/{number}.grib",
        "2026-02-02T00:00:00Z",
        10,
        str(number) * 64,
        "gauges",
        f"day{number}.grib",
        (day, day),
        "coverage of the gauges",
        f"mark-{number}",
    )
    span = {"valid_time": [f"{day}T00:00Z", f"2026-01-0{number + 1}T00:00Z"]}
    data = xr.Dataset({"rain": ("x", np.full(3, float(number), dtype="float32"), {"units": "mm/h"})})
    return emit(
        Artifact(data, directory / f"d{number}.nc", "grid", "netcdf", span, span, ["rain"], physical=PHYSICAL),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [retrieval], (), {}),
        run_context=RUN,
    )


def test_a_product_of_two_files_keeps_the_source_files_of_both(tmp_path):
    files = [_day(tmp_path, 1), _day(tmp_path, 2)]
    path = write_result(tmp_path, "r.nc", inputs={"left": [ProductFiles(files)]})
    for file in files:
        file.unlink()
        file.with_name(file.name + ".provenance.json").unlink()

    with open_file(path) as opened:
        kept = canonical_json(root_field(opened.record, "products"))

    assert "day1.grib" in kept
    assert "day2.grib" in kept


@pytest.mark.parametrize("inputs", [{}, {"left": []}], ids=["no_role", "role_without_a_product"])
def test_a_result_that_names_no_product_in_a_role_is_refused(tmp_path, inputs):
    with pytest.raises(EmitError):
        write_result(tmp_path, "r.nc", inputs=inputs)
    assert not (tmp_path / "r.nc").exists()
