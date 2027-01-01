"""The `align` example of the page on changing the time step runs as written, and what it refuses."""

from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import resolve
from hydro_fetch.resampling.align import Axis, align
from hydro_fetch.resampling.share import ResamplingError, Sampled

PAGE = Path(__file__).parents[2] / "docs" / "python" / "change-time-step.md"


def test_the_align_example_runs_as_written():
    blocks = PAGE.read_text(encoding="utf-8").split("```python\n")[1:]
    example = next(block.split("```")[0] for block in blocks if "out = align(" in block)
    hours = np.array(["2026-01-01T00:00"], dtype="datetime64[ns]")
    centres = (np.arange(50) + 0.5) * 0.01
    rain = xr.DataArray(
        np.full((30, 50, 50), 2.0),
        coords={
            "time": hours[0] + np.arange(30) * np.timedelta64(2, "m"),
            "y": 37.0 - centres,
            "x": -76.5 + centres,
        },
        dims=("time", "y", "x"),
    )
    names = {"rain": rain, "hours": hours}
    exec(example, names)  # noqa: S102

    values = names["out"].values
    assert values.shape == (1, 5, 5)
    np.testing.assert_allclose(values, 2.0)  # 2 mm/h over the whole hour


@pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")
def test_a_reducer_without_a_smallest_share_is_refused_by_name():
    grid = Grid("EPSG:4326", (-76.5, -76.0), (36.5, 37.0), 5, 5)
    hours = np.array(["2026-01-01T00:00"], dtype="datetime64[ns]")
    rain = xr.DataArray(np.zeros((1, 5, 5)), dims=("time", "y", "x"), coords={"time": hours})
    with pytest.raises(ResamplingError, match="sum_scaled_up takes no smallest share"):
        align(
            Sampled(rain, None, None, "rate", "mm/h", "PT1H", "interval_start", grid=grid),
            Axis(grid, hours, "PT1H", "interval_start"),
            method=resolve("spatial_method", "average", {"smallest_share": 0.9}),
            reducer=resolve("temporal_reducer", "sum_scaled_up", {"timestep": "PT1H"}),
        )
