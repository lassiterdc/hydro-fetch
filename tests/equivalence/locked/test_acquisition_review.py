"""Reviewer tests of the acquisition and orchestration corpus.

Each test asks whether a case or a picker can tell the legacy behaviour from a wrong one, or whether
the equivalence tooling reads the declared tests as the corpus run does. Old values are read from the
stored today records, or both sides of a mutation run in this interpreter, so no test here needs the
locked environment.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from hydro_fetch.equivalence import corpus_record, lift_runner, reference_values, release_check

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "tests" / "equivalence" / "corpus"
SYSTEMS = ("acquisition", "orchestration")


@pytest.fixture(scope="module")
def modules():
    return {name: reference_values.load_module_file(CORPUS / f"{name}.py", prefix="_review_1f1") for name in SYSTEMS}


def _stored_cases(module, item_part):
    """``(case values, stored today outputs)`` of every declared case of the items naming ``item_part``."""
    found = []
    for target in module.EXPECTED:
        item = target.declaration.item
        if target.side == "today" and item_part in item:
            values = target.declaration.cases[target.case].values()
            found.append((values, reference_values.load(ROOT, item, target.case, "today").outputs))
    assert found, item_part
    return found


def test_release_check_finds_the_picker_of_every_stored_record():
    """The release check digests the same picker the records were captured with, shell rows included."""
    tests, errors = release_check._declared_tests(ROOT, set(SYSTEMS), {})
    assert not errors
    _, problems = release_check._evidence(ROOT, tests, None)
    assert [problem for problem in problems if "picker digest" in problem] == []


def test_a_bad_stored_record_fails_a_corpus_test(modules, monkeypatch):
    """``check`` is its own test, so a missing or outdated record fails the run."""
    tests, _ = release_check._declared_tests(ROOT, set(SYSTEMS), {})
    equivalence_tests = {declared.test for declared in tests}
    monkeypatch.setattr(reference_values, "check", lambda root, expected: corpus_record.Findings(("broken",)))
    for name, module in modules.items():
        failed = []
        for test_name, value in vars(module).items():
            if not test_name.startswith("test_") or test_name in equivalence_tests:
                continue
            try:
                value()
            except (AssertionError, pytest.fail.Exception):
                failed.append(test_name)
        assert failed, f"{name}: no test fails when reference_values.check reports a finding"


@pytest.mark.parametrize(
    ("item_part", "end_date"),
    [("water-level-data.py:75-122", "20250102"), ("water-level-data.py:123-206", "19280102")],
)
def test_co_ops_outputs_carry_the_requests(modules, item_part, end_date):
    """The requested end date and datum are named outputs, so a wrong request is seen."""
    stored = _stored_cases(modules["acquisition"], item_part)
    text = "\n".join(str(value) for _, outputs in stored for value in outputs.values())
    assert end_date in text
    assert "NAVD" in text


def test_an_aorc_case_loses_cells_to_the_clip(modules):
    """A new loader that never clips must not pass: some case keeps fewer cells than its store holds."""
    stored = _stored_cases(modules["acquisition"], "_a2_dwnld_aorc_pre_mrms.py:50-68")
    assert any(outputs["rainrate"].shape[1:] != values["data"].shape[1:] for values, outputs in stored)


def test_an_unzip_case_holds_a_file_of_another_day(modules):
    """A new decompressor that unzips every file must not pass."""
    stored = _stored_cases(modules["acquisition"], "ab_unzip_mrms_grib_nssl.sh")
    assert any(name.endswith(".gz") for _, outputs in stored for name in str(outputs["files"]).splitlines())


def test_a_reuse_case_reprocesses_an_export_that_recorded_errors(modules):
    """A new step that reuses any existing export must not pass: one prior export recorded errors."""
    stored = _stored_cases(modules["orchestration"], "_da2_resampling_to_same_tstep.py:156-207")
    assert any(not outputs["check"] and outputs["check2"] for _, outputs in stored)


@pytest.mark.parametrize("item_part", ["_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:100-133"])
def test_a_case_holds_an_output_of_another_day(modules, item_part):
    """A new step that ignores the month and day must not pass."""
    held = [
        (str(values["in_date"])[4:], str(name)[4:8])
        for values, _ in _stored_cases(modules["orchestration"], item_part)
        for key in ("prior", "stale", "unrelated")
        for name in values.get(key, [])
    ]
    assert any(month_day != name_day for month_day, name_day in held)


_UNZIP = "ab_unzip_mrms_grib_nssl.sh"
_MESONET = "c_download_mrms_mesonet.sh"
_SCRATCH = "_da2_resampling_to_same_tstep.py:115-139"
_REUSE = "_da2_resampling_to_same_tstep.py:156-207"
_NC_COLUMNS = 's_perf["to_nc_errors"] == "No errors") and (s_perf["problem_exporting_nc"]'
_ZARR_COLUMNS = 's_perf["to_zarr_errors"] == "No errors") and (s_perf["problem_exporting_zarr"]'

#: ``(row whose cases run, stored text that is changed, old, new)``, each a wrong new version of the row.
_MUTATIONS = {
    "unzip-ignores-leap-years": (_UNZIP, "__utils.sh", "-gt 0 ]] # not leap", "-ge 0 ]] # not leap"),
    "scratch-cleanup-ignores-the-day": (_SCRATCH, _SCRATCH, "{prev_yr}{in_date[4:]}*", "{prev_yr}*"),
    "nc-reuse-reads-the-zarr-columns": (_REUSE, _REUSE, _NC_COLUMNS, _ZARR_COLUMNS),
    "reuse-ignores-the-problem-flag": (_REUSE, _REUSE, ' and (s_perf["problem_exporting_zarr"] == False)', ""),
    "reuse-checks-latitude-only": (_REUSE, _REUSE, "dims=['latitude', \"longitude\"])\n", "dims=['latitude'])\n"),
    "first-download-day-moves": (_MESONET, _MESONET, "not_before_date=20240927", "not_before_date=20241001"),
    "first-download-day-is-excluded": (
        _MESONET,
        _MESONET,
        "processing_date < not_before_date",
        "processing_date <= not_before_date",
    ),
    "today-is-downloaded": (
        _MESONET,
        _MESONET,
        "processing_date >= TODAYS_DATE",
        "processing_date > TODAYS_DATE",
    ),
}


@pytest.mark.parametrize("name", list(_MUTATIONS))
def test_a_declared_case_tells_the_row_from_a_wrong_version(modules, tmp_path, name):
    """Run every case of the row on the stored text and on a changed copy: some result must differ."""
    row, text_of, old, new = _MUTATIONS[name]
    extractions = Path("tests/equivalence/extractions")
    shutil.copytree(ROOT / extractions, tmp_path / extractions)
    texts = [
        path
        for path in (tmp_path / extractions).rglob("*.txt")
        if text_of.split(":")[0] in path.parent.name and (":" not in text_of or path.stem == text_of.split(":")[1])
    ]
    assert len(texts) == 1, texts
    stored = texts[0].read_text(encoding="utf-8")
    assert old in stored, f"the mutation no longer applies to {texts[0].name}"
    targets = [
        target
        for module in modules.values()
        for target in module.EXPECTED
        if target.side == "today" and row in str(target.declaration.item)
    ]
    assert targets, row

    def outputs(root, target):
        run = target.runner or lift_runner.run_lift
        return run(root, target.declaration, target.picker, target.case).outputs

    before = [outputs(tmp_path, target) for target in targets]
    texts[0].write_text(stored.replace(old, new), encoding="utf-8")
    differing = [
        target.case
        for target, unchanged in zip(targets, before, strict=True)
        if set(reference_values.compare_old(unchanged, outputs(tmp_path, target)).values())
        != {reference_values.IDENTICAL}
    ]
    assert differing, f"no case of {row} sees: {name}"
