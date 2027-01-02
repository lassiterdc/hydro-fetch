"""Reviewer test: the preserved mean states how much of its cells was measured."""

from __future__ import annotations

import numpy as np

from hydro_fetch.reduction.apply import apply_map
from hydro_fetch.reduction.legacy import cell_mean
from tests.reduction.products import GRID, cell_box, features


def test_the_preserved_mean_does_not_report_a_half_measured_cell_as_whole():
    areas = features({"west": cell_box(0.2, 0.2, 0.3, 0.3), "east": cell_box(3.2, 0.2, 0.3, 0.3)})
    made = cell_mean(areas, GRID, projection="EPSG:2284", through="none")
    needed, cell = np.unique(made.row * GRID.nx + made.column, return_inverse=True)
    values = np.tile([2.0, 4.0], (1, 1))
    half = np.full((1, needed.size), 0.5)
    out = apply_map(made, cell, {"rain": (values, None, half)}, {}, smallest_share=0.0, steps=())
    # The old rule counts both cells alike; half of each was measured.
    np.testing.assert_allclose(out["rain"], [[3.0, 3.0]])
    np.testing.assert_allclose(out["rain_area_share"], [[0.5, 0.5]])
