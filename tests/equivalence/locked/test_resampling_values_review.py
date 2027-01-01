"""Review of the comparison with the old text: which target cells it reports as fed by several blocks.

The blocks of input cells are counted from the top and from the left of the input grid (OD-6). The
counts the comparison prints per class have to be those of these blocks.
"""

from __future__ import annotations

import contextlib
import io
import re

import numpy as np
import pytest

from . import test_resampling_values as compared


class _Shown:
    """Stands for `capsys`, whose `disabled` blocks let the lines through to `sys.stdout`."""

    def disabled(self):
        return contextlib.nullcontext()


def _blocks_along(low_edge_distance: np.ndarray) -> np.ndarray:
    """Return the number of blocks each target cell takes from, from its edges in input cells."""
    low = np.minimum(low_edge_distance[:-1], low_edge_distance[1:])
    high = np.maximum(low_edge_distance[:-1], low_edge_distance[1:])
    first = np.floor(low + 1e-6).astype(int)
    last = np.ceil(high - 1e-6).astype(int) - 1
    return last // compared.BLOCK - first // compared.BLOCK + 1


@pytest.mark.parametrize("direction", ["finer", "coarser"])
def test_the_classes_are_those_of_blocks_counted_from_the_top_and_the_left(direction):
    (low, step, cells), (target_low, target_step, targets) = compared._DIRECTIONS[direction]
    edges = target_low + np.arange(targets + 1) * target_step
    from_left = _blocks_along((edges - low) / step)
    # Latitude ascends in the values, and the blocks of rows start at the northern edge.
    from_top = _blocks_along((low + cells * step - edges) / step)
    fed = np.outer(from_top, from_left)

    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        compared.test_regridding_in_blocks(_Shown(), direction)
    found = {
        int(blocks): int(count)
        for blocks, count in re.findall(r"cells fed by (\d) blocks \((\d+)\)", printed.getvalue())
    }

    values = compared._regridding_values(direction)()
    old = compared._old(compared._regridding, compared.corpus._pick_regridding, direction)["regridded"].values
    assert old.shape == (values["target_latitude"].size, values["target_longitude"].size)
    expected = {blocks: int(((fed == blocks) & np.isfinite(old)).sum()) for blocks in (1, 2, 4)}

    assert found == expected
