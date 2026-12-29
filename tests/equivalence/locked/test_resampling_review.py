"""Review tests of chunk C3: the gap cases and the hand-worked check of the pipeline."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hydro_fetch.equivalence import reference_values

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "tests/equivalence/corpus"


def _corpus(name: str):
    return reference_values.load_module_file(CORPUS / f"{name}.py")


@pytest.mark.parametrize("declaration", ["_prepare_a1_month", "_prepare_a1_day"])
def test_the_gap_case_hands_a_missing_time_to_both_sides(declaration: str, tmp_path: Path):
    """DR-8: the inputs a defect affects get their own case.

    The built inputs are all that the old text and the new side receive, so a series whose gap was
    averaged away while building cannot tell a kept gap filling from any other treatment.
    """
    case = getattr(_corpus("resampling"), declaration).cases["gaps"]

    series = case.build(case.values(), tmp_path)["ds"].rainrate

    steps = np.diff(series.time.values)
    assert bool(np.isnan(series.values).any()) or len(set(steps.tolist())) > 1


@pytest.mark.parametrize(
    "output",
    ["filled_rainrate", "correction_factor_mean", "daily_total", "ref_fill_total", "hours_of_ref_fill"],
)
def test_the_pipeline_hand_worked_case_refuses_a_wrong_output(output: str):
    """DR-8 and DR-11: the right value of an adapted text is worked out by hand."""
    hand_worked = _corpus("correction")._hand_worked_pipeline
    stored = reference_values.load(
        ROOT,
        "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py:559-863",
        "default",
        "today",
    ).outputs
    assert stored is not None
    outputs = {name: SimpleNamespace(values=np.asarray(value.values)) for name, value in stored.items()}
    assert hand_worked(outputs)

    outputs[output] = SimpleNamespace(values=outputs[output].values * 2.0 + 1.0)

    assert not hand_worked(outputs)
