"""Reviewer's tests of the release check (DR-17): attribution, inventory, planning folder, history."""

from __future__ import annotations

import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import register
from hydro_fetch.equivalence import release_check as rc

from .test_release_check import SOURCE, A, _report, _repository


def test_a_test_belongs_to_its_register_row_system_whatever_its_module_is_called(tmp_path, monkeypatch):
    """The run report counts a test under its row's system, so the release check must too."""
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": False, "normalization": True},
        [{"system": "normalization", "path": A, "source": SOURCE}],
    )
    corpus = root / cr.RECORDS / "corpus"
    (corpus / "normalization.py").rename(corpus / "fitness.py")
    decision = rc.decide(root, _report(["fitness", "normalization"], {"normalization": {"passed": 1}}))
    assert decision.passes, decision.stops


def test_another_passing_test_does_not_hide_a_declared_test_that_did_not_run(tmp_path, monkeypatch):
    """pytest does not collect ``item_check``; the one pass counted is the plain test's."""
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )
    module = root / cr.RECORDS / "corpus" / "fitness.py"
    text = module.read_text(encoding="utf-8").replace("test_item = equivalence(", "item_check = equivalence(")
    module.write_text(text + "\n\ndef test_plain():\n    pass\n", encoding="utf-8")
    decision = rc.decide(root, _report(["fitness"], {"fitness": {"passed": 1}}))
    assert not decision.passes


def test_a_wrong_planning_folder_does_not_unrelease_every_system(tmp_path, monkeypatch):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": True}, [])
    wrong = tmp_path / "planning"
    (wrong / "system_designs" / "fitness" / "records").mkdir(parents=True)
    assert rc.main(["--root", str(root), "--planning", str(wrong), "--write"]) == 1
    assert [system.complete for system in register.system_records(root)] == [True]


@pytest.mark.parametrize("other", ["v10.1.0", "v0.1.0rc1"])
def test_history_of_another_version_does_not_count(tmp_path, monkeypatch, other):
    root, _ = _repository(tmp_path, monkeypatch, {"normalization": False}, [])
    (root / "HISTORY.md").write_text(f"# Changelog\n\n## {other}\n\n- normalization.\n", encoding="utf-8")
    decision = rc.decide(root, _report(["normalization"]), tag="v0.1.0")
    assert not decision.passes
