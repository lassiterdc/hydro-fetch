"""The place of the cells: the registered grid, and the match of a file with its stated pattern."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import TYPE_CHECKING, Any

import numpy as np
import xarray as xr

from hydro_fetch.markers import replaces
from hydro_fetch.normalization.readers import SourceFileError
from hydro_fetch.product.grid import Grid

if TYPE_CHECKING:
    from hydro_fetch.normalization.sources import Description

__all__ = ["TOLERANCE_CELLS", "centres", "check_coordinates", "match", "signed", "wrapped"]

TOLERANCE_CELLS = 0.01
"""How far a coordinate of a file may lie from its place in the stated pattern, in cells."""

# As in the cut of `acquisition`: an edge of the registry is the nearest fraction with such a denominator.
_LIMIT = 1_000_000


def _rising(edges: tuple[float, float], count: int) -> np.ndarray:
    low, high = (Fraction(edge).limit_denominator(_LIMIT) for edge in edges)
    step = (high - low) / count
    first = low + step / 2
    scale = math.lcm(first.denominator, step.denominator)
    # Whole numbers divided once: each centre is the double nearest to its exact value.
    return (int(first * scale) + int(step * scale) * np.arange(count, dtype=np.int64)) / scale


@replaces(
    "_old_code_to_refactor/hpc/__utils.py:157-196",
    pair_id="mrms-grid-corners",
)
def centres(grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Return the cell centres of a registered grid, x from west to east and y from north to south."""
    return _rising(grid.x, grid.nx), _rising(grid.y, grid.ny)[::-1]


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:139-143",
    pair_id="mrms-signed-longitudes",
)
def signed(longitudes: Any) -> np.ndarray:
    """Return longitudes counted from -180 to 180."""
    values = np.asarray(longitudes)
    return np.where(values > 180, values - 360, values)


def wrapped(differences: np.ndarray) -> np.ndarray:
    """Return differences of longitudes without whole turns, from -180 to 180."""
    return (differences + 180) % 360 - 180


def check_coordinates(x: np.ndarray, y: np.ndarray, description: Description, grid: Grid, file: str) -> None:
    """Refuse coordinates of a file that are not those of the registered grid in the stated pattern.

    Args:
        x: The longitudes of the file, in its own order and count.
        y: The latitudes of the file, in its own order.
        description: The description of the source, which states the pattern.
        grid: The registered grid, which states the number of cells.
        file: The name of the file, for the message.

    Raises:
        SourceFileError: The number of cells differs, or a coordinate is off by more than
            ``TOLERANCE_CELLS``.
    """
    pattern = description.grid
    assert pattern is not None  # a reader of fields requires the entry
    for name, what, values, axis, edges, count in (
        ("longitude", "columns", x, pattern.x, grid.x, grid.nx),
        ("latitude", "rows", y, pattern.y, grid.y, grid.ny),
    ):
        if values.shape != (count,):
            raise SourceFileError(f"{file}: {values.size} {what}, the registered grid has {count}")
        expected = axis.first + axis.step * np.arange(count, dtype=np.float64)
        off = values - expected
        if name == "longitude":
            off = wrapped(off)
        wrong = np.flatnonzero(~(np.abs(off) <= TOLERANCE_CELLS * (edges[1] - edges[0]) / count))
        if wrong.size:
            index = int(wrong[0])
            raise SourceFileError(
                f"{file}: {name} {index} is {float(values[index])}, off by {float(off[index]):.6g} degrees "
                f"from {float(expected[index])} of the stated pattern"
            )


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:144-149",
    pair_id="mrms-registered-places",
)
@replaces(
    "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:182-410",
    pair_id="mrms-combined-day",
)
@replaces(
    "_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py:69-145",
    pair_id="mrms-gage-reference-grid",
)
def match(data: xr.Dataset, description: Description, grid: Grid, file: str) -> xr.Dataset:
    """Give the cells of ``data`` their registered place.

    The coordinates ``longitude`` and ``latitude`` are compared with the stated pattern and then
    replaced by the registered ones. Rows that run from south to north are turned. No value is read.

    Raises:
        SourceFileError: The coordinates are not those of the pattern; see ``check_coordinates``.
    """
    check_coordinates(data["longitude"].values, data["latitude"].values, description, grid, file)
    assert description.grid is not None
    turned = {}
    if description.grid.x.step < 0:
        turned["longitude"] = slice(None, None, -1)
    if description.grid.y.step > 0:
        turned["latitude"] = slice(None, None, -1)
    if turned:
        data = data.isel(turned)
    x, y = centres(grid)
    return data.assign_coords(longitude=x, latitude=y)
