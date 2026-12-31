"""Reviewer's tests of the fitness reading: a kept grouping must come from the old text.

A row that keeps the year, month and year-month groupings has to be compared through the grouping
names the old code defines. A year or month the picker derives from the dates on its own stays the
same when the old code groups by something else.
"""

from __future__ import annotations

import numpy as np
import pytest

from hydro_fetch.equivalence import lift_runner

from ..corpus import fitness
from .test_fitness_review import ROOT, _mutated_root


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("'date.year'", "'date.dayofyear'", id="wrong-year-grouping"),
        pytest.param("'date.month'", "'date.day'", id="wrong-month-grouping"),
    ],
)
def test_a_wrong_diagnostics_grouping_changes_the_compared_outputs(tmp_path, old, new):
    run = (fitness._prepare_da3b_load, fitness._pick_da3b_load)
    original = lift_runner.run_lift(ROOT, *run, case="default").outputs
    mutated_root = _mutated_root(tmp_path, fitness.DA3B_LOAD, old, new)
    mutated = lift_runner.run_lift(mutated_root, *run, case="default").outputs
    assert original.keys() != mutated.keys() or any(
        not np.array_equal(original[name], mutated[name]) for name in original
    )
