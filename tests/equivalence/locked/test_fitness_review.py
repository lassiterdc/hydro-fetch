"""Reviewer's tests of the fitness corpus (C5): a wrong calculation must change what is compared.

Each test copies the stored texts, puts one error into the calculation a row names, and runs the
same case through the same picker. Equal outputs mean a new implementation with that error passes.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import lift_runner
from hydro_fetch.equivalence.corpus_record import parse_key
from hydro_fetch.equivalence.extraction_store import STORE, text_path

from ..corpus import fitness

ROOT = Path(__file__).resolve().parents[3]


def _mutated_root(folder: Path, key: str, old: str, new: str) -> Path:
    shutil.copytree(ROOT / STORE, folder / STORE)
    item = parse_key(key)
    stored = text_path(folder, item)
    adapted = text_path(folder, item, ".adapted.txt")
    for path in (stored, adapted):
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig")
            assert old in text, f"{path.name} no longer holds {old!r}"
            path.write_text(text.replace(old, new), encoding="utf-8")
    if adapted.is_file():
        diff = lift_runner.adapted_diff(stored.read_text(encoding="utf-8"), adapted.read_text(encoding="utf-8"))
        text_path(folder, item, ".diff").write_text(diff, encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("declaration", "picker", "key", "old", "new"),
    [
        pytest.param(
            fitness._prepare_cgen_plots,
            fitness._pick_cgen_plots,
            fitness.CGEN_PLOTS,
            ".sum().plot",
            ".max().plot",
            id="F9-annual-maximum-for-annual-total",
        ),
        pytest.param(
            fitness._prepare_a0_hexbin,
            fitness._pick_a0_hexbin,
            fitness.A0_FRAC,
            "return s_within_tol.sum()/len(s_within_tol)",
            "return 0.0",
            id="F15-agreement-fraction-always-zero",
        ),
        pytest.param(
            fitness._prepare_a0_yearly,
            fitness._pick_a0_yearly,
            fitness.A0_YEARLY,
            'ds_subset.groupby("year").sum()',
            'ds_subset.groupby("year").mean()',
            id="F17-yearly-mean-for-yearly-total",
        ),
        pytest.param(
            fitness._prepare_a0_monthly,
            fitness._pick_a0_monthly,
            fitness.A0_MONTHLY,
            'ds_subset.groupby("year_month").sum()',
            '(ds_subset.groupby("year_month").sum() * 2)',
            id="F18-doubled-year-month-total",
        ),
        pytest.param(
            fitness._prepare_bgen_hexbins,
            fitness._pick_bgen_hexbins,
            fitness.BGEN_HEXBINS,
            "ds_sub_yr = ds_subset.sel(date = yr)",
            "ds_sub_yr = ds_subset",
            id="F6-every-year-plot-draws-all-years",
        ),
        pytest.param(
            fitness._prepare_a0_yearly,
            fitness._pick_a0_yearly,
            fitness.A0_YEARLY,
            "ds_subset_yearly_totals.sel(year = str(yr))",
            "ds_subset_yearly_totals.isel(year = 0)",
            id="F17-every-year-plot-draws-the-first-year",
        ),
        pytest.param(
            fitness._prepare_a0_monthly,
            fitness._pick_a0_monthly,
            fitness.A0_MONTHLY,
            "ds_subset_yearmonthly_totals.sel(year_month = str(yr_mnth))",
            "ds_subset_yearmonthly_totals.isel(year_month = 0)",
            id="F18-every-month-plot-draws-the-first-month",
        ),
        pytest.param(
            fitness._prepare_bgenv_hist,
            fitness._bgenv_hist_pick,
            fitness.BGENV_HIST,
            "mean_dif = np.mean(dif)",
            "mean_dif = np.mean(dif) + 1.0",
            id="F22-wrong-mean-difference",
        ),
        pytest.param(
            fitness._prepare_bgenv_hist,
            fitness._bgenv_hist_pick,
            fitness.BGENV_HIST,
            "st.norm.interval(confidence=0.95, loc=mean_dif, scale=st.sem(dif))",
            "st.norm.interval(confidence=0.5, loc=mean_dif, scale=st.sem(dif))",
            id="F22-wrong-interval",
        ),
        pytest.param(
            fitness._prepare_da3b_groups,
            fitness._pick_da3b_groups,
            fitness.DA3B_GROUPS,
            '.groupby(group_var).min(dim = "date"',
            '.groupby(group_var).max(dim = "date"',
            id="F32-wrong-smallest-value-by-year",
        ),
    ],
)
def test_an_error_in_the_named_calculation_changes_the_compared_outputs(tmp_path, declaration, picker, key, old, new):
    original = lift_runner.run_lift(ROOT, declaration, picker, case="default").outputs
    mutated = lift_runner.run_lift(_mutated_root(tmp_path, key, old, new), declaration, picker, case="default").outputs
    assert original.keys() != mutated.keys() or any(
        not np.array_equal(original[name], mutated[name]) for name in original
    )
