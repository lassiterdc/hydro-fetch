"""Tests of the decorator and failure report: one outcome per test and rulings scoped to one output and case."""

from __future__ import annotations

import contextlib
import dataclasses
import platform
import time
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import failure_report as fr
from hydro_fetch.equivalence import licence, rulings
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from .._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"
B = f"{LEGACY}/b.py"
SOURCE = "y = x + 1\n"


@pytest.fixture(autouse=True)
def _fresh_corrections():
    fr.clear_accepted_corrections()
    yield
    fr.clear_accepted_corrections()


def _lock_text(python: str) -> str:
    return f"# python: {python}\n# machine: {platform.machine()}\nnumpy==1.2.3\n"


def _fake_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "environment"
    folder.mkdir(exist_ok=True)
    test_lock = folder / "lock.txt"
    old_lock = folder / "old-lock.txt"
    test_lock.write_text(_lock_text(platform.python_version()), encoding="utf-8")
    old_lock.write_text(_lock_text(platform.python_version()), encoding="utf-8")
    settings = folder / "settings.toml"
    settings.write_text(env.SETTINGS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(env, "LOCK_PATHS", {"test": test_lock, "old": old_lock})
    monkeypatch.setattr(env, "SETTINGS_PATH", settings)
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [])
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")


def _key(source: str) -> str:
    return f"{A}:1-{len(source.splitlines())}"


def _repo(
    tmp_path: Path,
    source: str = SOURCE,
    *,
    register: bool = True,
    rulings_text: str = "",
) -> tuple[Path, str]:
    key = _key(source)
    root = make_repo(tmp_path, {A: source, B: "y = 1\n"})
    cr.write_manifest(root)
    es.write(root, [key])
    (root / "tests/equivalence/rulings.toml").write_text(rulings_text, encoding="utf-8")
    if register:
        table = root / "tests/equivalence/new_code/fitness.py"
        table.parent.mkdir(parents=True, exist_ok=True)
        table.write_text(f'REGISTERED = "{key}"\n', encoding="utf-8")
    return root, key


def fields(root: Path, key: str = _key(SOURCE), **changes: Any) -> dict[str, Any]:
    last = int(key.rsplit("-", 1)[1])
    values: dict[str, Any] = {
        "path": A,
        "start_line": 1,
        "end_line": last,
        "segment_digest": label(RULE, cut_range(root, A, 1, last)),
        "extraction_method": "lifted",
        "operation_class": "elementwise",
        "rejected_arms": RejectedArms("add"),
        "reference_value": None,
        "known_limits": (),
    }
    return {**values, **changes}


class Stored:
    def __init__(
        self,
        value: Any,
        environment: str = "same",
        digest: str | None = None,
        digests: Any = None,
        unverified: bool = False,
    ) -> None:
        self.value = value
        self.environment = environment
        self.declaration_digest = digest
        self.digests = digests
        self.unverified = unverified

    def agrees(self, value: Any) -> bool:
        return value == self.value


def _declaration(
    key: str = _key(SOURCE),
    prepare: Callable[..., Any] | None = None,
    cases: dict[str, lr.Case] | None = None,
    adapted: bool = False,
) -> lr.Declaration:
    if prepare is None:

        def default_prepare(loaded):
            return {"x": loaded["x"]}, {}

        prepare = default_prepare
    if cases is None:
        cases = {"default": lr.Case(lambda: {"n": 1}, lambda values, folder: {"x": values["n"]})}
    return lr.lift(key, cases=cases, adapted=adapted)(prepare)


def _run(
    root: Path,
    new: Callable[[Any], Any],
    *,
    key: str = _key(SOURCE),
    evidence: dict[str, Any] | None = None,
    decl: lr.Declaration | None = None,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    verdicts: Mapping[str, str] | None = None,
    case: str | None = None,
    licences: Mapping[str, Any] | None = None,
    hand_worked: Any = None,
    right: Any = None,
    compare: Callable[[Any, Any], bool] | None = None,
) -> None:
    decl = decl if decl is not None else _declaration(key)

    @equivalence(
        Evidence(**(evidence or fields(root, key))),
        compare,
        decl,
        new,
        verdicts,
        case=case,
        root=root,
        licences=licences,
        hand_worked=hand_worked,
        right=right,
    )
    def test_case(namespace):
        return picker(namespace) if picker is not None else {"y": namespace["y"]}

    test_case()


def _run_picker(
    root: Path,
    new: Callable[[Any], Any],
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    decl: lr.Declaration,
    *,
    key: str,
) -> None:
    equivalence(Evidence(**(fields(root, key))), None, decl, new, root=root)(picker)()


def _ruling(**changes: Any) -> str:
    values: dict[str, Any] = {
        "kind": "defect",
        "item": _key(SOURCE),
        "output": "y",
        "cases": ["default"],
        "decision": "kept",
        "date": "2026-12-28",
        "words": "the developer said so",
    }
    values.update(changes)
    cases = values["cases"]
    assert isinstance(cases, list)
    cases_text = "[" + ", ".join(f'"{case}"' for case in cases) + "]"
    return (
        "[[ruling]]\n"
        f'kind = "{values["kind"]}"\n'
        f'item = "{values["item"]}"\n'
        f'output = "{values["output"]}"\n'
        f"cases = {cases_text}\n"
        f'decision = "{values["decision"]}"\n'
        f"date = {values['date']}\n"
        f'words = "{values["words"]}"\n'
    )


def _pick_y(namespace):
    return {"y": namespace["y"]}


def _prepare_one(loaded):
    return {"x": 1}, {}


def test_evidence_refusals(tmp_path, monkeypatch):
    root, key = _repo(tmp_path)
    with pytest.raises(TypeError):
        Evidence(**{name: value for name, value in fields(root, key).items() if name != "operation_class"})
    with pytest.raises(ValueError):
        Evidence(**fields(root, key, operation_class="other"))
    with pytest.raises(ValueError):
        Evidence(**fields(root, key, known_limits=("other",)))
    with pytest.raises(ValueError, match="not an item"):
        _run(root, lambda inputs: {"y": 2}, key=key, evidence=fields(root, key, end_line=2))
    with pytest.raises(ValueError, match="tuple"):
        RejectedArms("add", f"{B}:1-1")
    with pytest.raises(ValueError, match="not an item"):
        _run(
            root,
            lambda inputs: {"y": 2},
            key=key,
            evidence=fields(root, key, rejected_arms=RejectedArms("add", (f"{B}:1-9",))),
        )
    with pytest.raises(ValueError, match="stored value"):
        Evidence(**fields(root, key, reference_value=3.14))
    assert Evidence(**fields(root, key, reference_value=Stored({"y": 2})))


def test_no_table_entry_raises_its_subclass_only_after_old_side_and_licences(tmp_path):
    root, key = _repo(tmp_path, register=False)
    called = []
    new_called = []

    def new(inputs):
        new_called.append(True)
        return {"y": 2}

    def prepare(loaded):
        called.append("old")
        return {"x": 1}, {}

    decl = _declaration(key, prepare=prepare)
    with pytest.raises(fr.NotRegisteredError) as error:
        _run(root, new, key=key, decl=decl)
    assert isinstance(error.value, fr.NewWrongError)
    assert called == ["old"] and new_called == []
    with pytest.raises(fr.VoidError):
        _run(root, new, key=key, decl=decl, licences={"y": licence.Tolerance()})
    assert called == ["old", "old"] and new_called == []


def test_citation_runs_before_skip_and_table_entry(tmp_path):
    root, key = _repo(tmp_path, register=False)
    evidence = fields(root, key, segment_digest="bad", rejected_arms=RejectedArms("add", (f"{B}:1-1",)))
    with pytest.raises(fr.VoidError):
        _run(root, lambda inputs: {"y": 2}, key=key, evidence=evidence)


def test_other_versions_skip_until_ruled_out(tmp_path):
    root, key = _repo(tmp_path)
    evidence = fields(root, key, rejected_arms=RejectedArms("add", (f"{B}:1-1",)))
    for verdicts in (None, {f"{B}:1-1": "scope-in"}):
        with pytest.raises(unittest.SkipTest, match="b.py:1-1"):
            _run(root, lambda inputs: {"y": 1 / 0}, key=key, evidence=evidence, verdicts=verdicts)
    _run(root, lambda inputs: {"y": 2}, key=key, evidence=evidence, verdicts={f"{B}:1-1": "discard"})


def test_settings_apply_before_the_old_side_and_restore_at_the_end(tmp_path, monkeypatch):
    root, key = _repo(tmp_path)
    events = []

    @contextlib.contextmanager
    def fake_settings(name):
        events.append(("enter", name))
        try:
            yield
        finally:
            events.append(("exit", name))

    monkeypatch.setattr(rv, "_calculation_settings", fake_settings)

    def prepare(loaded):
        events.append("old")
        return {"x": 1}, {}

    def picker(namespace):
        events.append("pick")
        return {"y": namespace["y"]}

    def new(inputs):
        events.append("new")
        return {"y": 2}

    _run(root, new, key=key, decl=_declaration(key, prepare=prepare), picker=picker)
    name = env.current_name()
    assert events == [("enter", name), "old", "pick", "new", ("exit", name)]


def test_a_setting_that_does_not_read_back_gives_void(tmp_path, monkeypatch):
    root, key = _repo(tmp_path)
    called = []

    class Failing:
        def __enter__(self):
            raise ValueError("the calculation settings did not read back")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(rv, "_calculation_settings", lambda name: Failing())

    def prepare(loaded):
        called.append("old")
        return {"x": 1}, {}

    with pytest.raises(fr.VoidError, match="calculation settings"):
        _run(root, lambda inputs: {"y": 2}, key=key, decl=_declaration(key, prepare=prepare))
    assert called == []


def test_a_failing_old_side_gives_void(tmp_path):
    root, key = _repo(tmp_path, "raise RuntimeError('boom')\n")
    with pytest.raises(fr.VoidError, match="old side"):
        _run(root, lambda inputs: {"y": 2}, key=key)


def test_a_bad_tolerance_is_void_before_the_today_record(tmp_path):
    root, key = _repo(tmp_path)
    evidence = fields(root, key, reference_value=Stored({"y": 99}))
    with pytest.raises(fr.VoidError):
        _run(
            root,
            lambda inputs: {"y": 2},
            key=key,
            evidence=evidence,
            licences={"y": licence.Tolerance()},
        )


def test_a_wrong_stored_value_gives_oracle_unstable_before_the_table_entry(tmp_path):
    root, key = _repo(tmp_path, register=False)
    evidence = fields(root, key, reference_value=Stored({"y": 99}))
    new_called = []
    with pytest.raises(fr.OracleUnstableError):
        _run(root, lambda inputs: new_called.append(True) or {"y": 2}, key=key, evidence=evidence)
    assert new_called == []


def test_a_stored_value_with_another_declaration_digest_is_not_void(tmp_path):
    root, key = _repo(tmp_path)
    evidence = fields(root, key, reference_value=Stored({"y": 99}, digest="another"))
    _run(root, lambda inputs: {"y": 2}, key=key, evidence=evidence)
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 3}, key=key, evidence=evidence)


def test_a_stored_value_from_another_environment_is_not_environment_drift(tmp_path):
    root, key = _repo(tmp_path)
    evidence = fields(root, key, reference_value=Stored({"y": 99}, environment="moved"))
    _run(root, lambda inputs: {"y": 2}, key=key, evidence=evidence)
    assert not hasattr(fr, "EnvironmentDriftError")


def test_a_hand_worked_lift_failure_is_lift_wrong(tmp_path):
    root, key = _repo(tmp_path, register=False)
    with pytest.raises(fr.LiftWrongError):
        _run(root, lambda inputs: {"y": 2}, key=key, hand_worked={"y": 3})
    with pytest.raises(fr.LiftWrongError):
        _run(root, lambda inputs: {"y": 2}, key=key, hand_worked=lambda outputs: outputs["y"] == 3)
    root_ok, key_ok = _repo(tmp_path / "ok")
    _run(root_ok, lambda inputs: {"y": 2}, key=key_ok, hand_worked={"y": 2})


def test_oracle_unstable_beats_lift_wrong_and_lift_wrong_beats_not_registered(tmp_path):
    root, key = _repo(tmp_path, register=False)
    evidence = fields(root, key, reference_value=Stored({"y": 99}))
    with pytest.raises(fr.OracleUnstableError):
        _run(root, lambda inputs: {"y": 2}, key=key, evidence=evidence, hand_worked={"y": 3})
    with pytest.raises(fr.LiftWrongError):
        _run(root, lambda inputs: {"y": 2}, key=key, hand_worked={"y": 3})


def test_a_missing_or_raising_or_wrong_new_side_fails_new_wrong(tmp_path):
    root, key = _repo(tmp_path)

    def missing(inputs):
        from hydro_fetch import not_yet  # noqa: F401

    def raising(inputs):
        raise ValueError("boom")

    for new in (missing, lambda inputs: {"y": 3}, lambda inputs: 3, raising):
        with pytest.raises(fr.NewWrongError):
            _run(root, new, key=key)


def test_a_missing_library_of_the_new_side_gives_void(tmp_path):
    root, key = _repo(tmp_path)

    def library(inputs):
        import not_a_library  # noqa: F401

    with pytest.raises(fr.VoidError, match="library"):
        _run(root, library, key=key)


def test_a_comparison_that_raises_gives_void(tmp_path):
    root, key = _repo(tmp_path)
    with pytest.raises(fr.VoidError, match="comparison"):
        _run(root, lambda inputs: {"y": 2}, key=key, compare=lambda a, b: 1 / 0)


def test_rulings_are_read_last(tmp_path):
    root, key = _repo(tmp_path)
    (root / "tests/equivalence/rulings.toml").unlink()
    new_called = []
    with pytest.raises(rulings.RulingError):
        _run(root, lambda inputs: new_called.append(True) or {"y": 2}, key=key)
    assert new_called == [True]


def test_inputs_and_old_value_are_isolated(tmp_path):
    shared = [1]
    root, key = _repo(tmp_path / "shared", "y = x\n")

    def prepare(loaded):
        return {"x": shared}, {}

    def picker(namespace):
        return {"y": np.array(namespace["y"])}

    def edits_old(inputs):
        shared.append(2)
        return {"y": np.array(shared)}

    with pytest.raises(fr.NewWrongError):
        _run(root, edits_old, key=key, decl=_declaration(key, prepare=prepare), picker=picker)

    root2, key2 = _repo(tmp_path / "fresh", "y = x\n")

    def values():
        return {"n": [1]}

    def build(values, folder):
        return {"x": list(values["n"])}

    def prepare_x(loaded):
        return {"x": loaded["x"]}, {}

    def picker_x(namespace):
        return {"y": np.array(namespace["y"])}

    def edits_inputs(inputs):
        inputs["x"].append(2)
        return {"y": np.array(inputs["x"])}

    cases = {"only": lr.Case(values=values, build=build)}
    decl = lr.lift(key2, cases=cases)(prepare_x)
    with pytest.raises(fr.NewWrongError):
        _run(root2, edits_inputs, key=key2, decl=decl, picker=picker_x, case="only")


def test_stand_in_is_gone_when_the_new_side_runs(tmp_path):
    root, key = _repo(tmp_path, "y = time.time()\n")
    original = time.time

    @lr.lift(key)
    def prepare(loaded):
        return {"time": time}, {"time.time": lambda: 7.0}

    def new(inputs):
        return {"y": 7.0 if time.time is original else -1.0}

    _run(root, new, key=key, decl=prepare)


def test_a_damaged_or_missing_stored_record_does_not_stop_the_comparison(tmp_path):
    root, key = _repo(tmp_path)
    _run(root, lambda inputs: {"y": 2}, key=key)
    record = rv.record_path(root, key, "default", "today")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{not json", encoding="utf-8")
    _run(root, lambda inputs: {"y": 2}, key=key)
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 3}, key=key)


def test_an_outdated_today_record_is_ignored_not_void(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    root, key = _repo(tmp_path)
    declaration = lr.lift(key)(_prepare_one)
    stored = rv.capture_today(root, declaration, _pick_y)
    rv._store(root, key, "default", "today", dataclasses.replace(stored.digests, prepare="another"), {"y": 99})
    _run_picker(root, lambda inputs: {"y": 2}, _pick_y, declaration, key=key)


def test_a_valid_today_record_that_differs_gives_oracle_unstable(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    root, key = _repo(tmp_path)
    declaration = lr.lift(key)(_prepare_one)
    stored = rv.capture_today(root, declaration, _pick_y)
    rv._store(root, key, "default", "today", stored.digests, {"y": 99})
    with pytest.raises(fr.OracleUnstableError):
        _run_picker(root, lambda inputs: {"y": 2}, _pick_y, declaration, key=key)


def test_a_ruling_on_one_output_does_not_excuse_another_output(tmp_path):
    source = "y = x + 1\nz = x + 2\n"
    root, key = _repo(tmp_path, source, rulings_text=_ruling(item=_key(source), decision="kept"))

    def picker(namespace):
        return {"y": namespace["y"], "z": namespace["z"]}

    def new(inputs):
        return {"y": 9, "z": 3}

    with pytest.raises(fr.OldWrongPreservedError):
        _run(root, new, key=key, picker=picker)

    def new_other(inputs):
        return {"y": 2, "z": 99}

    with pytest.raises(fr.NewWrongError):
        _run(root, new_other, key=key, picker=picker)

    _run(root, lambda inputs: {"y": 2, "z": 3}, key=key, picker=picker)


def test_a_ruling_on_one_case_does_not_excuse_another_case(tmp_path):
    source = "y = x + 1\n"
    root, key = _repo(tmp_path, source, rulings_text=_ruling(item=_key(source), cases=["a"], decision="kept"))
    cases = {
        name: lr.Case(lambda value=value: {"n": value}, lambda values, folder: {"x": values["n"]})
        for name, value in (("a", 1), ("b", 10))
    }
    decl = _declaration(key, cases=cases)
    with pytest.raises(fr.OldWrongPreservedError):
        _run(root, lambda inputs: {"y": 9}, key=key, decl=decl, case="a")
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 19}, key=key, decl=decl, case="b")
    _run(root, lambda inputs: {"y": 11}, key=key, decl=decl, case="b")


def test_a_right_correction_passes_and_is_counted(tmp_path):
    root, key = _repo(tmp_path, rulings_text=_ruling(item=_key(SOURCE), decision="corrected"))
    _run(root, lambda inputs: {"y": 3}, key=key, right={"y": 3})
    assert fr.accepted_corrections() == (fr.Correction(key, "y", "default"),)


def test_a_right_correction_with_a_callable_check(tmp_path):
    root, key = _repo(tmp_path, rulings_text=_ruling(item=_key(SOURCE), decision="corrected"))
    _run(root, lambda inputs: {"y": 3}, key=key, right=lambda output, value: output == "y" and value == 3)
    assert len(fr.accepted_corrections()) == 1


def test_a_wrong_correction_fails_new_wrong(tmp_path):
    root, key = _repo(tmp_path, rulings_text=_ruling(item=_key(SOURCE), decision="corrected"))
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 4}, key=key, right={"y": 3})
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 3}, key=key)
    assert fr.accepted_corrections() == ()


def test_a_correction_does_not_excuse_another_output(tmp_path):
    source = "y = x + 1\nz = x + 2\n"
    root, key = _repo(tmp_path, source, rulings_text=_ruling(item=_key(source), decision="corrected"))

    def picker(namespace):
        return {"y": namespace["y"], "z": namespace["z"]}

    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 3, "z": 99}, key=key, picker=picker, right={"y": 3})
    assert fr.accepted_corrections() == ()
    _run(root, lambda inputs: {"y": 3, "z": 3}, key=key, picker=picker, right={"y": 3})
    assert fr.accepted_corrections() == (fr.Correction(key, "y", "default"),)


def test_a_kept_ruling_still_requires_exact_equality(tmp_path):
    root, key = _repo(tmp_path, rulings_text=_ruling(item=_key(SOURCE), decision="kept"))
    _run(root, lambda inputs: {"y": 2}, key=key)
    with pytest.raises(fr.OldWrongPreservedError):
        _run(root, lambda inputs: {"y": 3}, key=key)


def test_a_made_up_ruling_target_is_refused(tmp_path):
    root, key = _repo(tmp_path, rulings_text=_ruling(item=_key(SOURCE), output="nope"))
    with pytest.raises(rulings.RulingError, match="output"):
        _run(root, lambda inputs: {"y": 2}, key=key)
    root2, key2 = _repo(tmp_path / "case", rulings_text=_ruling(item=_key(SOURCE), cases=["nope"]))
    with pytest.raises(rulings.RulingError, match="case"):
        _run(root2, lambda inputs: {"y": 2}, key=key2)


def test_several_outputs_give_the_first_outcome_in_order(tmp_path):
    source = "y = x + 1\nz = x + 2\n"
    ruling = _ruling(item=_key(source), output="y", decision="corrected")
    root, key = _repo(tmp_path, source, rulings_text=ruling)

    def picker(namespace):
        return {"y": namespace["y"], "z": namespace["z"]}

    # NEW-WRONG comes before OLD-WRONG-PRESERVED, and an accepted correction does not hide a failure.
    root2, key2 = _repo(tmp_path / "kept", source, rulings_text=_ruling(item=_key(source), output="z", decision="kept"))
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 3, "z": 99}, key=key, picker=picker, right={"y": 3})
    assert fr.accepted_corrections() == ()
    with pytest.raises(fr.NewWrongError):
        _run(root2, lambda inputs: {"y": 99, "z": 9}, key=key2, picker=picker)
    _run(root, lambda inputs: {"y": 3, "z": 3}, key=key, picker=picker, right={"y": 3})
    assert len(fr.accepted_corrections()) == 1


def test_both_corrected_outputs_are_counted(tmp_path):
    source = "y = x + 1\nz = x + 2\n"
    text = _ruling(item=_key(source), output="y", decision="corrected") + _ruling(
        item=_key(source), output="z", decision="corrected"
    )
    root, key = _repo(tmp_path, source, rulings_text=text)

    def picker(namespace):
        return {"y": namespace["y"], "z": namespace["z"]}

    _run(root, lambda inputs: {"y": 3, "z": 4}, key=key, picker=picker, right={"y": 3, "z": 4})
    assert sorted(entry.output for entry in fr.accepted_corrections()) == ["y", "z"]
