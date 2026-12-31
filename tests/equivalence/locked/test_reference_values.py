"""Tests of stored reference values: capture in two processes, validity, checking and comparison."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence import value_codec
from hydro_fetch.equivalence.corpus_record import Clean, Findings, parse_key

from .._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"


def _empty_values():
    return {}


def _values_one():
    return {"n": 1}


def _empty_build(values, folder):
    return {}


def _pick_y(namespace):
    return {"y": namespace["y"]}


def _pick_y_plain(namespace):
    return {"y": namespace["y"] + 0}


def _prepare_empty(loaded):
    return {}, {}


def _prepare_also_empty(loaded):
    pass
    return {}, {}


def _declaration(item, prepare=None, cases=None, adapted=False):
    chosen = cases if cases is not None else {"default": lr.Case(_empty_values, _empty_build)}
    return lr.Declaration(
        item=item,
        supporting=(),
        cases=chosen,
        adapted=adapted,
        prepare=_prepare_empty if prepare is None else prepare,
    )


def _lock_text(python: str) -> str:
    return f"# python: {python}\n# machine: {platform.machine()}\nnumpy==1.2.3\n"


def _fake_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, old_python=None, test_python=None):
    folder = tmp_path / "environment"
    folder.mkdir(exist_ok=True)
    test_lock = folder / "lock.txt"
    old_lock = folder / "old-lock.txt"
    test_lock.write_text(_lock_text(test_python or platform.python_version()), encoding="utf-8")
    old_lock.write_text(_lock_text(old_python or platform.python_version()), encoding="utf-8")
    settings = folder / "settings.toml"
    settings.write_text(env.SETTINGS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(env, "LOCK_PATHS", {"test": test_lock, "old": old_lock})
    monkeypatch.setattr(env, "SETTINGS_PATH", settings)
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [])
    return test_lock, old_lock, settings


def _repo(tmp_path: Path, source: str = "y = 1\n") -> tuple[Path, str]:
    whole = f"{A}:1-{len(source.splitlines())}"
    root = make_repo(tmp_path, {A: source})
    es.write(root, [whole])
    return root, whole


def test_capture_today_writes_a_record_with_five_digests_and_identity(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 41 + 1\n")
    declaration = _declaration(whole)

    stored = rv.capture_today(root, declaration, _pick_y)

    assert stored.outputs == {"y": 42}
    assert stored.item == whole and stored.source == whole and stored.case == "default" and stored.side == "today"
    assert stored.error is None and not stored.unverified
    assert stored.identity == env.identity("test")
    assert stored.digests.environment == lr.environment_digest()
    npz = rv.archive_path(root, whole, "default", "today")
    json_file = rv.record_path(root, whole, "default", "today")
    assert npz.is_file() and json_file.is_file()
    assert sorted(entry.name for entry in json_file.parent.iterdir()) == ["default.today.json", "default.today.npz"]
    record = json.loads(json_file.read_text(encoding="utf-8"))
    assert set(record) == {"archive", "digests", "error", "identity", "source"}
    assert set(record["digests"]) == set(rv.DIGEST_FIELDS)
    assert record["archive"] == value_codec.label(npz.read_bytes())
    assert record["identity"] == env.identity("test").as_dict()
    assert record["source"] == whole
    assert record["error"] is None


def test_a_value_whose_two_runs_differ_is_not_written(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "import os\ny = os.getpid()\n")
    declaration = _declaration(whole)

    with pytest.raises(rv.ReferenceValueError, match="the two runs differ"):
        rv.capture_today(root, declaration, _pick_y)

    json_file = rv.record_path(root, whole, "default", "today")
    assert not json_file.exists()
    assert not rv.archive_path(root, whole, "default", "today").exists()
    assert not json_file.parent.exists() or not any(json_file.parent.iterdir())


def test_capture_today_refuses_a_failing_text_and_writes_nothing(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 1 / 0\n")

    with pytest.raises(rv.ReferenceValueError, match="ZeroDivisionError"):
        rv.capture_today(root, _declaration(whole), _pick_y)

    assert not rv.record_path(root, whole, "default", "today").exists()
    assert not rv.archive_path(root, whole, "default", "today").exists()


def test_capture_old_marks_a_text_that_cannot_run_unverified(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    root, whole = _repo(tmp_path, "y = 1 / 0\n")
    declaration = _declaration(whole)

    stored = rv.capture_old(root, declaration, _pick_y)

    assert stored.unverified
    assert stored.error is not None and "ZeroDivisionError" in stored.error
    assert stored.archive is None and stored.outputs is None
    assert rv.record_path(root, whole, "default", "old").is_file()
    assert not rv.archive_path(root, whole, "default", "old").exists()
    state = rv.status(root, declaration, _pick_y, "default", "old")
    assert state.valid and state.problems == () and not state.usable
    assert not stored.agrees({"y": 1})


def test_old_capture_runs_the_unedited_text_and_today_capture_the_adapted_copy(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    root, whole = _repo(tmp_path, "y = 1\n")
    adapted = "y = 2\n"
    folder = root / es.STORE / A
    (folder / "1-1.adapted.txt").write_text(adapted, encoding="utf-8")
    original = (folder / "1-1.txt").read_text(encoding="utf-8")
    (folder / "1-1.diff").write_text(lr.adapted_diff(original, adapted), encoding="utf-8")
    declaration = _declaration(whole, adapted=True)

    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    old = rv.capture_old(root, declaration, _pick_y)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    today = rv.capture_today(root, declaration, _pick_y)

    assert old.outputs == {"y": 1}
    assert today.outputs == {"y": 2}
    assert old.digests.texts != today.digests.texts
    assert rv.status(root, declaration, _pick_y, "default", "old").valid
    assert rv.status(root, declaration, _pick_y, "default", "today").valid


def test_an_old_record_stays_valid_under_another_test_lock(tmp_path, monkeypatch):
    test_lock, old_lock, _ = _fake_environment(tmp_path, monkeypatch, old_python="3.11.9")
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    root, whole = _repo(tmp_path, "y = 5\n")
    declaration = _declaration(whole)
    with monkeypatch.context() as patch:
        patch.setattr(env.platform, "python_version", lambda: "3.11.9")
        stored = rv.capture_old(root, declaration, _pick_y)

    assert stored.identity.python_version == "3.11.9"
    assert rv.status(root, declaration, _pick_y, "default", "old").valid

    test_lock.write_text(_lock_text("3.14.1"), encoding="utf-8")
    state = rv.status(root, declaration, _pick_y, "default", "old")
    assert state.valid and state.problems == ()

    old_lock.write_text(_lock_text("3.11.9") + "# note\n", encoding="utf-8")
    state = rv.status(root, declaration, _pick_y, "default", "old")
    assert not state.valid
    assert any("outdated" in problem and "lock digest" in problem for problem in state.problems)


def test_today_record_must_match_its_text_declaration_and_case_digests(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 1\n")
    declaration = _declaration(whole)
    rv.capture_today(root, declaration, _pick_y)

    def problems(prepare=declaration, picker=_pick_y):
        state = rv.status(root, prepare, picker, "default", "today")
        assert not state.valid
        return " ".join(state.problems)

    text_file = es.text_path(root, parse_key(whole))
    original = text_file.read_bytes()
    text_file.write_text("y = 7\n", encoding="utf-8")
    assert "texts digest" in problems()
    text_file.write_bytes(original)
    assert rv.status(root, declaration, _pick_y, "default", "today").valid

    changed_prepare = _declaration(whole, prepare=_prepare_also_empty)
    assert "prepare digest" in problems(prepare=changed_prepare)
    assert "picker digest" in problems(picker=_pick_y_plain)
    changed_case = _declaration(whole, cases={"default": lr.Case(_values_one, _empty_build)})
    assert "case digest" in problems(prepare=changed_case)


def test_a_today_record_survives_only_a_changed_sys_version(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 1\n")
    declaration = _declaration(whole)
    rv.capture_today(root, declaration, _pick_y)

    with monkeypatch.context() as patch:
        patch.setattr(sys, "version", sys.version + " another build")
        state = rv.status(root, declaration, _pick_y, "default", "today")
    assert state.valid and state.problems == ()


def test_each_environment_fact_changed_alone_is_named(tmp_path, monkeypatch):
    test_lock, _, settings = _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 1\n")
    declaration = _declaration(whole)
    rv.capture_today(root, declaration, _pick_y)

    def problems() -> tuple[str, ...]:
        return rv.status(root, declaration, _pick_y, "default", "today").problems

    lock_text = test_lock.read_text(encoding="utf-8")
    test_lock.write_text(lock_text + "# note\n", encoding="utf-8")
    assert problems() == ("outdated: lock digest changed",)
    test_lock.write_text(lock_text, encoding="utf-8")
    assert problems() == ()

    with monkeypatch.context() as patch:
        patch.setattr(env.platform, "python_version", lambda: "3.14.1")
        assert problems() == ("outdated: python version changed",)

    with monkeypatch.context() as patch:
        patch.setattr(env.platform, "machine", lambda: "aarch64")
        assert problems() == ("outdated: machine type changed",)

    settings_text = settings.read_text(encoding="utf-8")
    settings.write_text(settings_text + "\n# note\n", encoding="utf-8")
    assert problems() == ("outdated: settings digest changed",)


def test_check_names_missing_outdated_and_damaged_records(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 1\n")
    declaration = _declaration(whole)
    expected = [rv.Expected(declaration, _pick_y, "default", "today")]

    rv.capture_today(root, declaration, _pick_y)
    clean = rv.check(root, expected)
    assert isinstance(clean, Clean) and clean.figures == {"records": 1}

    json_file = rv.record_path(root, whole, "default", "today")
    json_file.unlink()
    found = rv.check(root, expected)
    assert isinstance(found, Findings) and len(found.findings) == 1
    assert "missing" in found.findings[0] and "default.today" in found.findings[0]

    rv.capture_today(root, declaration, _pick_y)
    npz = rv.archive_path(root, whole, "default", "today")
    good = npz.read_bytes()
    npz.write_bytes(good + b"junk")
    found = rv.check(root, expected)
    assert isinstance(found, Findings) and "damaged" in found.findings[0]
    npz.write_bytes(good)
    assert isinstance(rv.check(root, expected), Clean)

    text_file = es.text_path(root, parse_key(whole))
    original = text_file.read_bytes()
    text_file.write_text("y = 2\n", encoding="utf-8")
    found = rv.check(root, expected)
    assert isinstance(found, Findings)
    assert "outdated" in found.findings[0] and "texts digest" in found.findings[0]
    text_file.write_bytes(original)
    assert isinstance(rv.check(root, expected), Clean)

    json_file.write_text("{not json", encoding="utf-8")
    found = rv.check(root, expected)
    assert isinstance(found, Findings) and "damaged" in found.findings[0]


def test_compare_old_classifies_identical_numbers_and_structural_differences():
    data = xr.DataArray(np.array([1.0, 2.0]), dims="x", coords={"x": [1, 2]}, name="v")
    old = {
        "same": np.array([1.0, np.nan]),
        "numbers": np.array([1.0, 2.0]),
        "array numbers": data,
        "missing": np.array([1.0, np.nan]),
        "dtype": np.array([1.0, 2.0]),
        "text": np.array(["a", "b"]),
        "boolean": np.array([True, False]),
        "coordinate": data,
        "only old": 1,
    }
    today = {
        "same": np.array([1.0, np.nan]),
        "numbers": np.array([1.0, 2.5]),
        "array numbers": data.assign_coords(x=[1, 2]).copy(data=np.array([1.0, 2.5])),
        "missing": np.array([1.0, 3.0]),
        "dtype": np.array([1.0, 2.0], dtype="float32"),
        "text": np.array(["a", "c"]),
        "boolean": np.array([True, True]),
        "coordinate": data.assign_coords(x=[1, 3]),
        "only new": 1,
    }

    assert rv.compare_old(old, today) == {
        "array numbers": rv.NUMBERS,
        "boolean": rv.DIFFERENT,
        "coordinate": rv.DIFFERENT,
        "dtype": rv.DIFFERENT,
        "missing": rv.DIFFERENT,
        "numbers": rv.NUMBERS,
        "only new": rv.DIFFERENT,
        "only old": rv.DIFFERENT,
        "same": rv.IDENTICAL,
        "text": rv.DIFFERENT,
    }


def test_oracle_unstable_uses_only_a_valid_today_record(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    root, whole = _repo(tmp_path, "y = 1\n")
    declaration = _declaration(whole)

    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 2}) is False

    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    old = rv.capture_old(root, declaration, _pick_y)
    assert old.outputs == {"y": 1}
    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 99}) is False

    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    rv.capture_today(root, declaration, _pick_y)
    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 1}) is False
    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 2}) is True

    text_file = es.text_path(root, parse_key(whole))
    original = text_file.read_bytes()
    text_file.write_text("y = 9\n", encoding="utf-8")
    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 2}) is False
    text_file.write_bytes(original)
    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 2}) is True

    rv.record_path(root, whole, "default", "today").write_text("{not json", encoding="utf-8")
    assert rv.oracle_unstable(root, declaration, _pick_y, "default", {"y": 2}) is False


def test_load_reads_a_value_and_refuses_damaged_records(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    root, whole = _repo(tmp_path, "y = 3\n")
    declaration = _declaration(whole)
    stored = rv.capture_today(root, declaration, _pick_y)

    assert stored.agrees({"y": 3})
    assert not stored.agrees({"y": 4})
    assert not stored.agrees({"y": 3, "extra": 1})

    json_file = rv.record_path(root, whole, "default", "today")
    record = json.loads(json_file.read_text(encoding="utf-8"))
    record["source"] = f"{LEGACY}/other.py:1-1"
    json_file.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(rv.ReferenceValueError, match="source"):
        rv.load(root, whole, "default", "today")
    record["source"] = whole
    record["error"] = "ZeroDivisionError: division by zero"
    json_file.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(rv.ReferenceValueError, match="archive or an error"):
        rv.load(root, whole, "default", "today")
    record["error"] = None
    del record["digests"]
    json_file.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(rv.ReferenceValueError, match="lacks fields: digests"):
        rv.load(root, whole, "default", "today")


def _write_corpus_module(path: Path, entries: list[tuple[str, str, str]], case: str = "only") -> None:
    """Write a corpus module declaring one lift per entry: (item key, name, picker body)."""
    blocks = [
        "from hydro_fetch.equivalence import lift_runner as lr",
        "from hydro_fetch.equivalence import reference_values as rv",
        "",
    ]
    expected: list[str] = []
    for index, (key, _name, picker) in enumerate(entries):
        blocks += [
            f"def values_{index}():",
            '    return {"n": 1}',
            "",
            f"def build_{index}(values, folder):",
            '    return {"n": values["n"]}',
            "",
            f'@lr.lift("{key}", cases={{{case!r}: lr.Case(values_{index}, build_{index})}})',
            f"def prepare_{index}(loaded):",
            '    return {"n": loaded["n"]}, {}',
            "",
            f"def picker_{index}(namespace):",
            f"    return {picker}",
            "",
        ]
        expected.append(f'    rv.Expected(prepare_{index}, picker_{index}, "{case}", "old"),')
        expected.append(f'    rv.Expected(prepare_{index}, picker_{index}, "{case}", "today"),')
    blocks.append("EXPECTED = [")
    blocks += expected
    blocks.append("]")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(blocks) + "\n", encoding="utf-8")


def _commit(root: Path, message: str) -> None:
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-q",
            "-m",
            message,
        ],
        check=True,
    )


def _capture_side(root: Path, module_path: Path, side: str) -> None:
    module = rv.load_module_file(module_path, prefix="_rv_capture")
    previous = os.environ.get(env.ENVIRONMENT_VARIABLE)
    os.environ[env.ENVIRONMENT_VARIABLE] = "old" if side == "old" else "test"
    try:
        for target in module.EXPECTED:
            if target.side == side:
                rv.capture(root, target.declaration, target.picker, target.case, side)
    finally:
        if previous is None:
            os.environ.pop(env.ENVIRONMENT_VARIABLE, None)
        else:
            os.environ[env.ENVIRONMENT_VARIABLE] = previous


def _recapture_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...] = ("a",)
) -> tuple[Path, Path, list[str]]:
    _fake_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {f"{LEGACY}/{name}.py": "y = n\n" for name in names})
    keys = [f"{LEGACY}/{name}.py:1-1" for name in names]
    es.write(root, keys)
    module_path = root / "tests/equivalence/corpus/sample.py"
    _write_corpus_module(
        module_path, [(key, name, '{"y": namespace["y"]}') for key, name in zip(keys, names, strict=True)]
    )
    for side in ("old", "today"):
        _capture_side(root, module_path, side)
    _commit(root, "first")
    return root, module_path, keys


def test_environment_differences_names_each_side_and_fact_once(tmp_path, monkeypatch):
    test_lock, old_lock, settings = _fake_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {f"{LEGACY}/a.py": "y = n\n"})
    key = f"{LEGACY}/a.py:1-1"
    es.write(root, [key])
    module_path = root / "tests/equivalence/corpus/sample.py"
    _write_corpus_module(module_path, [(key, "a", '{"y": namespace["y"]}')])
    _capture_side(root, module_path, "old")
    _capture_side(root, module_path, "today")

    assert rv.environment_differences(root) == []

    test_lock.write_text(test_lock.read_text(encoding="utf-8") + "# note\n", encoding="utf-8")
    assert [mismatch.fact for mismatch in rv.environment_differences(root)] == [
        "lock digest on the today side (1 records)"
    ]
    old_lock.write_text(old_lock.read_text(encoding="utf-8") + "# note\n", encoding="utf-8")
    settings.write_text(settings.read_text(encoding="utf-8") + "\n# note\n", encoding="utf-8")
    assert {mismatch.fact for mismatch in rv.environment_differences(root)} == {
        "lock digest on the today side (1 records)",
        "settings digest on the today side (1 records)",
        "lock digest on the old side (1 records)",
        "settings digest on the old side (1 records)",
    }


def test_environment_differences_leaves_an_unreadable_record_to_the_damage_check(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {f"{LEGACY}/a.py": "y = 1\n"})
    json_file = rv.record_path(root, f"{LEGACY}/a.py:1-1", "default", "today")
    json_file.parent.mkdir(parents=True)
    json_file.write_text("{not json", encoding="utf-8")

    assert rv.environment_differences(root) == []


def test_recapture_reports_the_counts_and_writes_nothing_when_clean(tmp_path, monkeypatch, capsys):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    before = rv.record_path(root, keys[0], "only", "today").read_bytes()

    outcome = rv.recapture(root, "today", against="HEAD", modules=[module_path])
    assert outcome.ok and outcome.values == 1 and outcome.failed == 0 and outcome.left_out == 0
    assert rv.record_path(root, keys[0], "only", "today").read_bytes() == before

    code = rv.main(["recapture", "--side", "today", "--root", str(root), "--module", str(module_path)])
    assert code == 0
    assert "compared 1 values and 0 failed texts" in capsys.readouterr().out


def test_recapture_writes_a_new_output_only_after_it_is_listed(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    _write_corpus_module(module_path, [(keys[0], "a", '{"y": namespace["y"], "z": 1}')])

    blocked = rv.recapture(root, "today", against="HEAD", modules=[module_path], write=True)
    assert not blocked.ok
    assert any("only/z" in problem for problem in blocked.problems)
    stored = rv.load(root, keys[0], "only", "today")
    assert stored.outputs is not None and "z" not in stored.outputs

    changes = tmp_path / "changes.toml"
    changes.write_text(f'[[row]]\nitem = "{keys[0]}"\nresult = "adds z"\nadded = ["only/z"]\n', encoding="utf-8")
    written = rv.recapture(root, "today", against="HEAD", changes=[changes], modules=[module_path], write=True)
    assert written.ok, written.problems
    stored = rv.load(root, keys[0], "only", "today")
    assert stored.outputs is not None and "z" in stored.outputs


def test_recapture_refuses_a_changed_value(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    _write_corpus_module(module_path, [(keys[0], "a", '{"y": namespace["y"] + 1}')])

    outcome = rv.recapture(root, "today", against="HEAD", modules=[module_path])
    assert not outcome.ok
    assert any("only/y" in problem and "differs from HEAD" in problem for problem in outcome.problems)


def test_recapture_requires_a_moved_output_to_equal_its_old_place(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    changes = tmp_path / "changes.toml"
    changes.write_text(
        f'[[row]]\nitem = "{keys[0]}"\nresult = "renames the case"\nmoved = ["renamed/y"]\n', encoding="utf-8"
    )

    _write_corpus_module(module_path, [(keys[0], "a", '{"y": namespace["y"] + 10}')], case="renamed")
    blocked = rv.recapture(root, "today", against="HEAD", changes=[changes], modules=[module_path], write=True)
    assert not blocked.ok
    assert any("differs from its old place" in problem for problem in blocked.problems)
    assert rv.record_path(root, keys[0], "only", "today").exists()

    _write_corpus_module(module_path, [(keys[0], "a", '{"y": namespace["y"]}')], case="renamed")
    written = rv.recapture(root, "today", against="HEAD", changes=[changes], modules=[module_path], write=True)
    assert written.ok, written.problems
    assert not rv.record_path(root, keys[0], "only", "today").exists()
    assert not rv.archive_path(root, keys[0], "only", "today").exists()
    assert rv.record_path(root, keys[0], "renamed", "today").is_file()


def test_recapture_with_listed_runs_only_the_named_items(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch, names=("a", "b"))
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    changes = tmp_path / "list.toml"
    changes.write_text(f'[[row]]\nitem = "{keys[0]}"\nresult = "nothing changed"\n', encoding="utf-8")

    outcome = rv.recapture(root, "today", changes=[changes], listed=True, modules=[module_path])
    assert outcome.ok and outcome.left_out == 1 and outcome.values == 1


def test_recapture_refuses_an_item_named_by_two_files(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    first = tmp_path / "one.toml"
    second = tmp_path / "two.toml"
    for path in (first, second):
        path.write_text(f'[[row]]\nitem = "{keys[0]}"\nresult = "nothing changed"\n', encoding="utf-8")

    outcome = rv.recapture(root, "today", changes=[first, second], modules=[module_path])
    assert not outcome.ok
    assert any("named by more than one row" in problem for problem in outcome.problems)
    code = rv.main(
        [
            "recapture",
            "--side",
            "today",
            "--root",
            str(root),
            "--module",
            str(module_path),
            "--changes",
            str(first),
            "--changes",
            str(second),
        ]
    )
    assert code == 1


def test_recapture_compares_a_failed_text_with_the_same_words(tmp_path, monkeypatch):
    _fake_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {f"{LEGACY}/a.py": "y = n / 0\n"})
    key = f"{LEGACY}/a.py:1-1"
    es.write(root, [key])
    module_path = root / "tests/equivalence/corpus/sample.py"
    _write_corpus_module(module_path, [(key, "a", '{"y": namespace["y"]}')])
    _capture_side(root, module_path, "old")
    _commit(root, "first")
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")

    clean = rv.recapture(root, "old", against="HEAD", modules=[module_path])
    assert clean.ok, clean.problems
    assert clean.values == 0 and clean.failed == 1

    text_file = es.text_path(root, parse_key(key))
    text_file.write_text("y = n\n", encoding="utf-8")
    ran = rv.recapture(root, "old", against="HEAD", modules=[module_path])
    assert not ran.ok
    assert any("failed at HEAD and runs now" in problem for problem in ran.problems)

    text_file.write_text("y = n + 'x'\n", encoding="utf-8")
    changed = rv.recapture(root, "old", against="HEAD", modules=[module_path])
    assert not changed.ok
    assert any("failed with a different error" in problem for problem in changed.problems)
