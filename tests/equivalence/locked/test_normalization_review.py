"""Review tests of the normalization corpus."""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import lift_runner, operation_class
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.corpus_record import Findings
from tests.equivalence.corpus import normalization as corpus

ROOT = Path(__file__).resolve().parents[3]


def _item_tests() -> dict:
    return {name: value for name, value in vars(corpus).items() if name.startswith("test_") and red.item_of(value)}


def test_a_bad_stored_value_fails_a_corpus_test(monkeypatch):
    """DR-4: the check of the stored values is its own test and fails the run."""
    seen = []

    def check(_root, expected):
        seen.extend(expected)
        return Findings(("planted: missing",))

    monkeypatch.setattr(rv, "check", check)
    failed = []
    for name, value in vars(corpus).items():
        if name.startswith("test_") and callable(value) and not red.item_of(value):
            try:
                value()
            except AssertionError:
                failed.append(name)

    assert failed, "no corpus test runs reference_values.check over the declared records"
    assert len(seen) >= len(corpus.EXPECTED)


def _changed_shift(values):
    return {**values, "rain": values["rain"] + 100.0}


def _changed_process(values):
    return {**values, "rainrate": values["rainrate"] + 1.0}


@pytest.mark.parametrize(
    ("declaration", "picker", "case", "change"),
    [
        ("a2_assign_prepare", "a2_assign_pick", "default", lambda v: {"times": v["times"] + np.timedelta64(1, "h")}),
        ("wshed_shift_prepare", "wshed_shift_pick_unsigned", "unsigned", _changed_shift),
        ("wshed_shift_prepare", "wshed_shift_pick_signed", "signed", _changed_shift),
        ("utils_convert_prepare", "utils_convert_pick", "west", lambda _: {"x": 100.0}),
        ("cmbn_timestep_prepare", "cmbn_timestep_pick_nc", "nc", lambda _: {"fname": "MRMS_201601200000.nc"}),
        (
            "cmbn_timestep_prepare",
            "cmbn_timestep_pick_grib",
            "grib2",
            lambda _: {"fname": "MRMS_20210101-120000.grib2"},
        ),
        ("cmbn_process_prepare", "cmbn_process_pick_standard", "standard", _changed_process),
        ("cmbn_process_prepare", "cmbn_process_pick_convert", "convert", _changed_process),
        ("cmbn_process_prepare", "cmbn_process_pick_nonstandard", "nonstandard", _changed_process),
    ],
)
def test_the_old_side_runs_on_the_declared_case(declaration, picker, case, change):
    """DR-3: each side gets a build of the case, so changed case values change the old value."""
    declared = getattr(corpus, declaration)
    pick = getattr(corpus, picker)
    chosen = declared.cases[case]
    changed = dataclasses.replace(
        declared,
        cases={case: lift_runner.Case(values=lambda: change(chosen.values()), build=chosen.build)},
    )

    before = lift_runner.run_lift(ROOT, declared, pick, case=case).outputs
    after = lift_runner.run_lift(ROOT, changed, pick, case=case).outputs

    assert set(rv.compare_old(before, after).values()) != {rv.IDENTICAL}


class _SeenError(Exception):
    pass


def test_remove_vars_gets_the_same_dataset_on_both_sides(tmp_path: Path):
    received = []

    def remove_vars(ds):
        received.append(ds)
        raise _SeenError

    with pytest.raises(_SeenError):
        corpus.utils_remove_pick_present({"remove_vars": remove_vars})
    case = corpus.utils_remove_prepare.cases["present"]

    xr.testing.assert_identical(received[0], case.build(case.values(), tmp_path)["ds"])


@pytest.mark.parametrize("name", sorted(_item_tests()))
def test_each_test_records_the_measured_operation_class(name):
    """call_classes.toml gets an entry for each call a corpus test reaches."""
    wrapper = _item_tests()[name]
    closure = inspect.getclosurevars(wrapper).nonlocals
    evidence = closure["evidence"]
    measured = operation_class.measure(ROOT, closure["declaration"], closure["test"])

    assert sorted({call.call for call in measured.unknown_calls}) == []
    assert evidence.operation_class == measured.operation_class


@pytest.mark.parametrize("case", ["default", "duplicates"])
def test_the_gage_text_has_an_old_value(case):
    """DR-4: the gage text runs in the old environment, so its old record holds a value."""
    stored = rv.load(ROOT, corpus.DWLD_KEY, case, "old")

    assert not stored.unverified, stored
