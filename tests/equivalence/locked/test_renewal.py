"""Tests of renewing the lock together with the stored values and the tolerances."""

from __future__ import annotations

import datetime
import os
import platform
import subprocess
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import licence
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.corpus_record import parse_key

from .._support import LEGACY, make_repo
from .test_reference_values import _capture_side, _commit, _write_corpus_module
from .test_reference_values import _fake_environment as _recapture_environment

A = f"{LEGACY}/fitness_item.py"
B = f"{LEGACY}/resampling_item.py"
SYSTEM_OF = {A: "fitness", B: "resampling"}
SOURCE_OF = {
    A: "import numpy as np\ny = np.mean(x)\n",
    B: "import numpy as np\ny = np.mean(x) + 0.0\n",
}


def _x_values():
    return {"x": np.array([1.0, 2.0, 3.0])}


def _x_build(values, folder):
    return {"x": values["x"]}


def pick_y(namespace):
    return {"y": float(namespace["y"])}


def _lock_text(python: str) -> str:
    return f"# python: {python}\n# machine: {platform.machine()}\nnumpy==2.0.0\nxarray==2026.1.0\n"


def _fake_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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
    return test_lock


def _declaration(item: str) -> lr.Declaration:
    def prepare(loaded):
        return {"x": loaded["x"]}, {}

    return lr.Declaration(item, (), {"default": lr.Case(_x_values, _x_build)}, False, prepare)


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, str]]:
    test_lock = _fake_environment(tmp_path, monkeypatch)
    files = dict(SOURCE_OF.items())
    root = make_repo(tmp_path / "repo", files)
    items = {}
    for path, source in files.items():
        whole = f"{path}:1-{len(source.splitlines())}"
        items[path] = whole
        (root / "tests/equivalence/register" / f"{path}.toml").parent.mkdir(parents=True, exist_ok=True)
        (root / "tests/equivalence/register" / f"{path}.toml").write_text(
            f'legacy_file = "{path}"\n\n[[item]]\nlines = [1, {len(source.splitlines())}]\n'
            f'verdict = "scope-in"\nsystem = "{SYSTEM_OF[path]}"\n',
            encoding="utf-8",
        )
    es.write(root, list(items.values()))
    (root / "tests/equivalence/call_classes.toml").write_text(
        '[functions]\n"numpy.mean" = "reduction"\n"numpy.add" = "elementwise"\n',
        encoding="utf-8",
    )
    return root, test_lock, items


def _capture(root: Path, monkeypatch: pytest.MonkeyPatch, declarations: dict[str, lr.Declaration]) -> None:
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    for declaration in declarations.values():
        rv.capture_old(root, declaration, pick_y)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    for declaration in declarations.values():
        rv.capture_today(root, declaration, pick_y)


def _tolerance_record(
    declaration: lr.Declaration,
    lock_digest: str,
    *,
    step: str = "numpy.mean",
    measured: float = 1e-6,
) -> licence.Record:
    return licence.Record(
        item=declaration.item,
        output="y",
        step=step,
        reason="The averaging sums in a different order.",
        confirmed_by="A. Reviewer",
        confirmed_at=datetime.date(2026, 12, 27),
        library="numpy",
        from_version="2.0.0",
        to_version="2.0.1",
        lock_digest=lock_digest,
        cases=(licence.CaseDigest("default", lr._case_spec(declaration.cases["default"])[1]),),
        measured_difference=measured,
        difference_64bit=1e-16,
    )


def _write_tolerances(root: Path, lock_digest: str, declarations: dict[str, lr.Declaration], **changes) -> None:
    by_system: dict[str, list[licence.Record]] = {}
    for declaration in declarations.values():
        system = SYSTEM_OF[declaration.item.rpartition(":")[0]]
        by_system.setdefault(system, []).append(_tolerance_record(declaration, lock_digest, **changes))
    for system, records in by_system.items():
        path = licence.licence_path(root, system)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(licence.format_system(system, records), encoding="utf-8")


def _moved(delta: float, calls: list[str] | None = None):
    def moved(root, declaration, picker, *, case, library, version, lock):
        if calls is not None:
            calls.append(declaration.item)
        return {"y": 2.0 + delta}

    return moved


def _snapshot(root: Path, lock: Path, items: dict[str, str]) -> dict[Path, bytes]:
    paths = [lock, *sorted((root / "tests/equivalence/licences").glob("*.toml"))]
    for whole in items.values():
        for side in ("old", "today"):
            paths.append(rv.record_path(root, whole, "default", side))
            paths.append(rv.archive_path(root, whole, "default", side))
    return {path: path.read_bytes() if path.exists() else b"" for path in paths}


def _targets(declarations: dict[str, lr.Declaration]) -> list[rv.Expected]:
    return [rv.Expected(declaration, pick_y, "default", "today") for declaration in declarations.values()]


def test_renewal_measures_every_tolerance_and_names_the_new_lock(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations)
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    new_digest = env.read_lock(new_lock).digest
    old_records = {whole: rv.load(root, whole, "default", "old") for whole in items.values()}
    calls: list[str] = []

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7, calls))

    assert outcome.applied and outcome.open == () and outcome.digest == new_digest
    assert set(calls) == set(items.values())
    assert test_lock.read_text(encoding="utf-8") == new_lock.read_text(encoding="utf-8")
    assert set(outcome.licences) == {"fitness", "resampling"}
    for whole in items.values():
        system = SYSTEM_OF[whole.rpartition(":")[0]]
        (record,) = licence.read_system(root, system)
        assert record.lock_digest == new_digest
        assert record.measured_difference == pytest.approx(2e-7)
        today = rv.load(root, whole, "default", "today")
        assert today.identity.lock_digest == new_digest
        assert today.outputs == {"y": 2.0}
        old_record = rv.load(root, whole, "default", "old")
        assert old_record.identity == old_records[whole].identity
        assert old_record.outputs == {"y": 2.0}
    for declaration in declarations.values():
        resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})
        assert resolved.holds, resolved.cause


def test_a_grown_tolerance_without_a_ruling_leaves_everything_as_it_was(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations, measured=1e-9)
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    before = _snapshot(root, test_lock, items)

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7))

    assert not outcome.applied
    assert any("grew" in line and "tolerance ruling" in line for line in outcome.open)
    assert _snapshot(root, test_lock, items) == before


def test_a_grown_tolerance_with_a_ruling_replaces_the_record(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations, measured=1e-9)
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    rules = "".join(
        f'[[ruling]]\nkind = "tolerance"\nitem = "{whole}"\noutput = "y"\ncases = ["default"]\n'
        'decision = "the larger difference is rounding"\ndate = 2026-12-27\nwords = "agreed"\n\n'
        for whole in items.values()
    )
    (root / "tests/equivalence/rulings.toml").write_text(rules, encoding="utf-8")

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7))

    assert outcome.applied, outcome.open
    assert any("grew" in line and "by ruling" in line for line in outcome.differences)
    for whole in items.values():
        system = SYSTEM_OF[whole.rpartition(":")[0]]
        (record,) = licence.read_system(root, system)
        assert record.measured_difference == pytest.approx(2e-7)
        assert record.lock_digest == env.read_lock(new_lock).digest


def test_a_tolerance_whose_step_is_gone_leaves_everything_as_it_was(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations, step="numpy.std")
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    before = _snapshot(root, test_lock, items)

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7))

    assert not outcome.applied
    assert any("cannot be measured" in line and "not among the measured calls" in line for line in outcome.open)
    assert _snapshot(root, test_lock, items) == before


def test_a_structural_change_without_a_ruling_leaves_everything_as_it_was(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations)
    whole = items[A]
    stored = rv.load(root, whole, "default", "today")
    rv._store(root, whole, "default", "today", stored.digests, {"y": np.array([np.nan])})
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    before = _snapshot(root, test_lock, items)

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7))

    assert not outcome.applied
    assert any("structural difference" in line or "missing values" in line for line in outcome.open)
    assert _snapshot(root, test_lock, items) == before


def test_a_numeric_change_in_a_stored_value_is_printed_and_does_not_stop_the_renewal(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations)
    whole = items[A]
    stored = rv.load(root, whole, "default", "today")
    rv._store(root, whole, "default", "today", stored.digests, {"y": 2.5})
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7))

    assert outcome.applied, outcome.open
    assert any(whole in line and "numbers changed" in line for line in outcome.differences)


def test_a_structural_change_with_a_renewal_ruling_is_accepted(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations)
    whole = items[A]
    stored = rv.load(root, whole, "default", "today")
    rv._store(root, whole, "default", "today", stored.digests, {"y": np.array([np.nan])})
    (root / "tests/equivalence/rulings.toml").write_text(
        "[[ruling]]\n"
        'kind = "renewal"\n'
        f'item = "{whole}"\n'
        'output = "y"\n'
        'cases = ["default"]\n'
        'decision = "the gap is now filled"\n'
        "date = 2026-12-27\n"
        'words = "agreed"\n',
        encoding="utf-8",
    )
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")

    outcome = rv.renew(root, new_lock, _targets(declarations), moved=_moved(2e-7))

    assert outcome.applied, outcome.open
    assert rv.load(root, whole, "default", "today").outputs == {"y": 2.0}


def test_the_renew_command_renews_a_lock(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    _write_tolerances(root, env.read_lock(test_lock).digest, declarations)
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    module = root / "tests/equivalence/corpus/items.py"
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(
        "import numpy as np\n"
        "from hydro_fetch.equivalence import lift_runner as lr\n"
        "from hydro_fetch.equivalence import reference_values as rv\n"
        "\n"
        "def _x_values():\n    return {'x': np.array([1.0, 2.0, 3.0])}\n"
        "\n"
        "def _x_build(values, folder):\n    return {'x': values['x']}\n"
        "\n"
        "def pick_y(namespace):\n    return {'y': float(namespace['y'])}\n"
        "\n"
        "def prepare(loaded):\n    return {'x': loaded['x']}, {}\n"
        "\n"
        f"DECLARATIONS = [lr.lift({items[A]!r}, cases={{'default': lr.Case(_x_values, _x_build)}})(prepare), "
        f"lr.lift({items[B]!r}, cases={{'default': lr.Case(_x_values, _x_build)}})(prepare)]\n"
        "TARGETS = [rv.Expected(declaration, pick_y, 'default', 'today') for declaration in DECLARATIONS]\n",
        encoding="utf-8",
    )
    calls: list[str] = []

    def fake_measure(root, declaration, picker, **kwargs):
        output = kwargs["outputs"][0]
        calls.append(output)
        return (licence.Measured(output, 1e-6, 1e-16, None, None),)

    monkeypatch.setattr(licence, "measure", fake_measure)

    assert rv.main(["renew", "--lock", str(new_lock), "--root", str(root), "--module", str(module)]) == 0

    assert sorted(calls) == ["y", "y"]
    assert test_lock.read_text(encoding="utf-8") == new_lock.read_text(encoding="utf-8")
    for system in ("fitness", "resampling"):
        (record,) = licence.read_system(root, system)
        assert record.lock_digest == env.read_lock(new_lock).digest


def test_the_renew_command_builds_a_temporary_environment_from_the_new_lock(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, declarations)
    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [env.Mismatch("lock digest", "old", "new")])
    built: list[Path] = []
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_build(lock, folder):
        built.append(lock.path)
        python = folder / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        return python

    def fake_run(command, **kwargs):
        calls.append((list(command), dict(kwargs["env"])))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(rv, "_build_renewal_environment", fake_build)
    monkeypatch.setattr(rv.subprocess, "run", fake_run)

    assert rv.main(["renew", "--lock", str(new_lock), "--root", str(root)]) == 0

    assert built == [new_lock.resolve()]
    command, environ = calls[0]
    assert command[1:] == [
        "-m",
        "hydro_fetch.equivalence.reference_values",
        "renew",
        "--lock",
        str(new_lock.resolve()),
        "--root",
        str(root.resolve()),
    ]
    assert environ[env.ENVIRONMENT_VARIABLE] == "test"
    assert environ["PYTHONPATH"].split(os.pathsep)[0] == str(env.ROOT / "src")


def test_renewal_runs_an_item_through_the_runner_its_target_declares(tmp_path, monkeypatch):
    root, test_lock, items = _repo(tmp_path, monkeypatch)
    declarations = {path: _declaration(whole) for path, whole in items.items()}
    _capture(root, monkeypatch, {A: declarations[A]})
    seen: list[str] = []

    def runner(root, declaration, picker, *, case, unedited=False, environment=None):
        seen.append(case)
        return lr.run_lift(root, declaration, picker, case=case)

    new_lock = tmp_path / "new-lock.txt"
    new_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")
    target = rv.Expected(declarations[A], pick_y, "default", "today", runner=runner)

    outcome = rv.renew(root, new_lock, [target])

    assert outcome.applied, outcome.open
    assert seen == ["default"]


def _failed_text_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    """A repository whose one old text fails, captured and committed."""
    _recapture_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {f"{LEGACY}/a.py": "y = n / 0\n"})
    key = f"{LEGACY}/a.py:1-1"
    es.write(root, [key])
    module_path = root / "tests/equivalence/corpus/sample.py"
    _write_corpus_module(module_path, [(key, "a", '{"y": namespace["y"], "n": namespace["n"]}')])
    _capture_side(root, module_path, "old")
    _commit(root, "first")
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    return root, module_path, key


def _recapture_listed(root: Path, module_path: Path, key: str, entry: str) -> rv.Recapture:
    changes = root.parent / "changes.toml"
    changes.write_text(f'[[row]]\nitem = "{key}"\n{entry}\n', encoding="utf-8")
    return rv.recapture(root, "old", changes=[changes], modules=[module_path], write=True)


@pytest.mark.parametrize(
    "entry",
    ['added = ["only"]', 'added = ["only/*"]', 'added = ["only/y"]', 'errors = { only = "ZeroDivisionError" }'],
)
def test_a_text_that_runs_now_is_refused_unless_every_output_is_named(tmp_path, monkeypatch, entry):
    root, module_path, key = _failed_text_repo(tmp_path, monkeypatch)
    es.text_path(root, parse_key(key)).write_text("y = n\n", encoding="utf-8")
    before = rv.record_path(root, key, "only", "old").read_bytes()

    outcome = _recapture_listed(root, module_path, key, entry)

    assert any("failed at HEAD and runs now" in problem for problem in outcome.problems)
    assert rv.record_path(root, key, "only", "old").read_bytes() == before
    assert not rv.archive_path(root, key, "only", "old").exists()


def test_a_text_that_runs_now_is_written_when_every_output_is_named(tmp_path, monkeypatch):
    root, module_path, key = _failed_text_repo(tmp_path, monkeypatch)
    es.text_path(root, parse_key(key)).write_text("y = n\n", encoding="utf-8")

    outcome = _recapture_listed(root, module_path, key, 'added = ["only/y", "only/n"]')

    assert outcome.ok, outcome.problems
    assert rv.load(root, key, "only", "old").outputs == {"y": 1, "n": 1}


def test_a_text_that_fails_otherwise_is_written_only_with_its_new_error_word_for_word(tmp_path, monkeypatch):
    root, module_path, key = _failed_text_repo(tmp_path, monkeypatch)
    es.text_path(root, parse_key(key)).write_text("y = n + 'x'\n", encoding="utf-8")
    error = "TypeError: unsupported operand type(s) for +: 'int' and 'str'"
    before = rv.record_path(root, key, "only", "old").read_bytes()

    for entry in ('added = ["only"]', 'added = ["only/*"]', f'errors = {{ only = "{error}." }}'):
        outcome = _recapture_listed(root, module_path, key, entry)
        assert any("failed with a different error" in problem for problem in outcome.problems), entry
        assert rv.record_path(root, key, "only", "old").read_bytes() == before

    outcome = _recapture_listed(root, module_path, key, f'errors = {{ only = "{error}" }}')

    assert outcome.ok, outcome.problems
    assert rv.load(root, key, "only", "old").error == error
