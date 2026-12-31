"""Reviewer's tests of the two CSV tables in the export comparison (DR-6)."""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import lift_runner, reference_values
from hydro_fetch.equivalence.corpus_record import parse_key
from hydro_fetch.equivalence.extraction_store import STORE, text_path

from ..corpus import shared as corpus

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("case", ["default_export", "duplicates_export"])
def test_both_sides_store_the_same_tables(case):
    """DR-6: every name the reading list adds is stored for both environments, with one value."""
    reading = tomllib.loads((ROOT / "tests/equivalence/reading/delivery.toml").read_text(encoding="utf-8"))
    names = [
        output for row in reading["row"] for name in row["added"] for head, output in [name.split("/")] if head == case
    ]
    assert names, case
    old = reference_values.load(ROOT, corpus.DWLD_KEY, case, "old").outputs
    today = reference_values.load(ROOT, corpus.DWLD_KEY, case, "today").outputs
    assert old is not None
    assert today is not None

    for name in names:
        np.testing.assert_array_equal(old[name], today[name])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "df_comb.to_csv(f_water_level_storm_surge)",
            "df_comb.assign(tide_ft=0.0).to_csv(f_water_level_storm_surge)",
            id="another-tide-in-the-first-table",
        ),
        pytest.param(
            "df_comb_hrly.to_csv(f_water_level_storm_surge_hrly)",
            "df_comb_hrly.assign(waterlevel_ft_hrly=0.0).to_csv(f_water_level_storm_surge_hrly)",
            id="another-level-in-the-hourly-table",
        ),
    ],
)
def test_an_error_in_a_written_table_changes_an_export_output(tmp_path, old, new):
    """Neither error reaches the gage text, the metadata or the gage point, so only the tables see it."""
    shutil.copytree(ROOT / STORE, tmp_path / STORE)
    item = parse_key(corpus.DWLD_KEY)
    stored = text_path(tmp_path, item)
    adapted = text_path(tmp_path, item, ".adapted.txt")
    for path in (stored, adapted):
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig")
            assert old in text, f"{path.name} no longer holds {old!r}"
            path.write_text(text.replace(old, new), encoding="utf-8")
    if adapted.is_file():
        diff = lift_runner.adapted_diff(stored.read_text(encoding="utf-8"), adapted.read_text(encoding="utf-8"))
        text_path(tmp_path, item, ".diff").write_text(diff, encoding="utf-8")

    def outputs(root, case):
        return lift_runner.run_lift(root, corpus.dwld_export, corpus.dwld_pick_export, case).outputs

    for case in corpus.dwld_export.cases:
        compared = reference_values.compare_old(outputs(ROOT, case), outputs(tmp_path, case))
        assert set(compared.values()) != {reference_values.IDENTICAL}, case
