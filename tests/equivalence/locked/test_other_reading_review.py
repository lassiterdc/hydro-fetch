"""Reviewer's tests of the reading of the other seven systems (DR-17).

A test asks for what the row's reason keeps. The mutation tests copy the stored texts, put one
error into a kept behaviour, and run every case of the row: some output must differ.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from hydro_fetch.equivalence import lift_runner, reference_values
from hydro_fetch.equivalence.corpus_record import parse_key
from hydro_fetch.equivalence.extraction_store import STORE, text_path

from ..corpus import acquisition, resampling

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
    ("key", "old", "new"),
    [
        pytest.param(
            resampling.REGIDDING,
            "missingfillval = 0",
            "missingfillval = -1",
            id="another-fill-value-outside-the-overlap",
        ),
        pytest.param(
            resampling.A1_MONTH,
            "ds.rainrate * hrs_in_month",
            "ds.rainrate * (31 * 24)",
            id="every-month-has-31-days",
        ),
    ],
)
def test_an_error_in_a_kept_behaviour_changes_an_output(tmp_path, key, old, new):
    targets = [
        target for target in resampling.EXPECTED if target.side == "today" and str(target.declaration.item) == key
    ]
    assert targets, key
    mutated_root = _mutated_root(tmp_path, key, old, new)

    def outputs(root, target):
        return lift_runner.run_lift(root, target.declaration, target.picker, target.case).outputs

    differing = [
        target.case
        for target in targets
        if set(reference_values.compare_old(outputs(ROOT, target), outputs(mutated_root, target)).values())
        != {reference_values.IDENTICAL}
    ]

    assert differing, f"no case of {key} sees the error"


@pytest.mark.parametrize("side", ["old", "today"])
def test_the_mesonet_cases_do_not_ask_for_scratch_files(side):
    """The reason keeps the listing, skip and unzip; the listing's scratch files are the old script's own."""
    asked = []
    for target in acquisition.EXPECTED:
        if target.side != side or "c_download_mrms_mesonet.sh" not in str(target.declaration.item):
            continue
        outputs = reference_values.load(ROOT, target.declaration.item, target.case, side).outputs
        assert outputs is not None
        asked += [
            name for value in outputs.values() for name in str(value).splitlines() if name.endswith((".html", ".txt"))
        ]

    assert not asked
