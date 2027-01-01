"""Review tests of the clip comparisons: the recorder, the four sides and the rulings."""

from __future__ import annotations

import builtins
import dataclasses
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence import reference_values, rulings
from hydro_fetch.equivalence.lift_runner import run_lift
from hydro_fetch.query import region as query_region

ROOT = Path(__file__).resolve().parents[3]

CLIP_OTHER = "_old_code_to_refactor/hpc/__utils.py:94-104"
CLIP_DOMAIN = "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py:208-214"

# The numbers each stored legacy text compares with, worked out by hand from that text: the extent of
# the target grid, and the first shape grown by 0.05 + 0.15 degree with 360 added to its longitudes.
LEGACY_BOUNDS = {
    ("other", "default"): [260.5, 30.5, 261.5, 31.5],
    ("other", "uneven"): [259.6234567, 30.1234567, 261.7654321, 32.7654321],
    ("domain", "default"): [279.8, 28.8, 281.2, 31.2],
    ("domain", "uneven"): [279.6765433, 28.9234567, 281.4345679, 31.9654321],
    ("domain", "two_shapes"): [279.8, 28.8, 281.2, 31.2],
    ("domain", "east_longitudes"): [639.8, 28.8, 641.2, 31.2],
}

ITEMS = {
    "other": ("_prepare_clip_other", "_pick_clip_other", "test_clip_to_another_dataset"),
    "domain": ("_prepare_clip_domain", "_pick_clip_domain", "test_clip_to_transposition_domain"),
}


@pytest.fixture(scope="module")
def corpus():
    return reference_values.load_module_file(ROOT / "tests/equivalence/corpus/query.py")


def _test_of(corpus, item: str, case: str):
    stem = ITEMS[item][2]
    return getattr(corpus, stem if case == "default" else f"{stem}_{case}")


@pytest.mark.parametrize(("item", "case"), sorted(LEGACY_BOUNDS))
def test_the_stored_legacy_text_gives_the_numbers_it_compares_with(corpus, item: str, case: str):
    prepare, pick, _ = ITEMS[item]

    old = run_lift(ROOT, getattr(corpus, prepare), getattr(corpus, pick), case=case)

    np.testing.assert_array_equal(old.outputs["bounds"], np.round(LEGACY_BOUNDS[item, case], 9))


@pytest.mark.parametrize(
    ("item", "function", "loaded_name"),
    [
        ("other", "clip_ds_to_another_ds", "clip"),
        ("domain", "clip_ds_to_transposition_domain", "ds"),
    ],
)
def test_the_bounds_follow_the_comparisons_and_not_the_inputs(
    corpus, item: str, function: str, loaded_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A picker that derived the rectangle from the case values would ignore these numbers."""
    prepare, pick, _ = ITEMS[item]
    case = getattr(corpus, prepare).cases["default"]
    loaded = case.build(case.values(), tmp_path)
    assert loaded[loaded_name].notes == {}
    monkeypatch.setattr(builtins, "_hydro_fetch_case", loaded, raising=False)

    def legacy(dataset, *_):
        return dataset.where(
            (dataset.latitude >= 29.25)
            & (dataset["latitude"] <= 31.75)
            & (dataset["longitude"] >= 260.125)
            & (dataset.longitude <= 281.5),
            drop=True,
        )

    outputs = getattr(corpus, pick)({function: legacy})

    np.testing.assert_array_equal(outputs["bounds"], [260.125, 29.25, 281.5, 31.75])


@pytest.mark.parametrize("step", [1e-6, -1e-6])
@pytest.mark.parametrize("side", range(4), ids=["min_lon", "min_lat", "max_lon", "max_lat"])
@pytest.mark.parametrize(("item", "case"), sorted(LEGACY_BOUNDS))
def test_a_rectangle_moved_on_one_side_fails(
    corpus, item: str, case: str, side: int, step: float, monkeypatch: pytest.MonkeyPatch
):
    """The move reaches the table through ``query.region``, as a wrong rectangle would."""
    region_on = query_region.region_on

    def moved(*args, **kwargs):
        found = region_on(*args, **kwargs)
        rectangle = list(found.rectangle)
        rectangle[side] += step
        return dataclasses.replace(found, rectangle=tuple(rectangle))

    monkeypatch.setattr(query_region, "region_on", moved)

    with pytest.raises(report.NewWrongError, match="bounds"):
        _test_of(corpus, item, case)()


def test_the_rulings_name_the_two_cases_and_both_outputs():
    entries = rulings.read(ROOT)

    found = sorted(
        (case, entry.output, entry.kind, entry.decision, entry.words)
        for entry in entries.for_item(CLIP_DOMAIN)
        for case in entry.cases
    )

    assert found == [
        (case + suffix, output, "defect", "corrected", "agreed on all")
        for case in ("east_longitudes", "two_shapes")
        for suffix, output in (("", "bounds"), ("_cut", "clipped"))
    ]
    assert entries.for_item(CLIP_OTHER) == ()
