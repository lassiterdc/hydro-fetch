"""Reviewer checks of `reduce`."""

from __future__ import annotations

import tracemalloc

import numpy as np

from hydro_fetch.product.grid import Grid
from hydro_fetch.reduction import reduce as module
from tests.reduction.products import RUN, cell_box, day, features, gridded, hours, requested, way


def test_two_distant_gages_do_not_read_the_ground_between_them_at_once(tmp_path, monkeypatch):
    """A block of times is bounded in memory, also when the needed cells lie far apart."""
    grid = Grid("EPSG:4326", (-80.0, -74.0), (35.0, 41.0), 600, 600)
    rain = np.ones((48, grid.ny, grid.nx), dtype="float32")
    parents = [
        gridded(tmp_path / f"d{n}.nc", hours(day(n + 1), 1), {"rain": (rain[:24], "amount", "mm")}, grid=grid)
        for n in range(2)
    ]

    def pair(column: int):
        return features(
            {"west": cell_box(0, 0, grid=grid).centroid, "east": cell_box(column, column, grid=grid).centroid}
        )

    # A small block, as a long record of a wide region makes of the ordinary one.
    monkeypatch.setattr(module, "BLOCK_BYTES", 64 * 1024)
    days = (day(1), day(2))

    def peak(column: int, name: str) -> int:
        gages = pair(column)
        tracemalloc.start()
        try:
            module.reduce(
                parents,
                way("one_cell", gages),
                gages,
                grid,
                tmp_path / name,
                format="netcdf",
                days=days,
                requested_extent=requested(days),
                lost_days={},
                run_context=RUN,
                memory=8000,
            )
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    peak(1, "warm.nc")  # imports and registries are loaded once
    near, far = peak(1, "near.nc"), peak(599, "far.nc")
    # One day of the rectangle between the distant gages is 24 x 600 x 600 x 4 bytes = 35 MB.
    assert far < near + 8e6, f"peak of {far / 1e6:.1f} MB for two distant cells, {near / 1e6:.1f} MB for two near ones"
