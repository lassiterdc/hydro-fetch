"""Reviewer tests of renewal and the licence check: the paths the injected ``moved`` runner and ``renew()`` bypass."""

from __future__ import annotations

import datetime
import importlib.util
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import licence
from hydro_fetch.equivalence import reference_values as rv

from . import test_renewal as base

_CORPUS = """\
import numpy as np

from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import reference_values as rv


def values():
    return {{"x": np.array([1.0, 2.0, 3.0])}}


def build(values, folder):
    return {{"x": values["x"]}}


def prepare(loaded):
    return {{"x": loaded["x"]}}, {{}}


def pick_y(namespace):
    return {{"y": float(namespace["y"])}}


DECLARATION = lr.Declaration({item!r}, (), {{"default": lr.Case(values, build)}}, False, prepare)
EXPECTED = [rv.Expected(DECLARATION, pick_y, "default", "today")]
"""


def _corpus(tmp_path: Path, item: str) -> Path:
    path = tmp_path / "corpus_module.py"
    path.write_text(_CORPUS.format(item=item), encoding="utf-8")
    return path


def _new_lock(tmp_path: Path, test_lock: Path, *, numpy: str = "2.0.0") -> Path:
    path = tmp_path / "new-lock.txt"
    text = test_lock.read_text(encoding="utf-8").replace("numpy==2.0.0", f"numpy=={numpy}")
    path.write_text(text + "# a new lock\n", encoding="utf-8")
    return path


def _captured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, only: str | None = None):
    root, test_lock, items = base._repo(tmp_path, monkeypatch)
    declarations = {path: base._declaration(whole) for path, whole in items.items() if only in (None, path)}
    base._capture(root, monkeypatch, declarations)
    return root, test_lock, items, declarations


def test_measure_runs_its_own_neighbouring_version_runner(tmp_path, monkeypatch):
    """Only the environment build is replaced, by this interpreter; the child process is real."""
    root, _, items = base._repo(tmp_path, monkeypatch)
    module_path = _corpus(tmp_path, items[base.A])
    spec = importlib.util.spec_from_file_location("_review_corpus", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "_review_corpus", module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(licence, "_build_moved_environment", lambda *args: Path(sys.executable))

    (result,) = licence.measure(
        root,
        module.DECLARATION,
        module.pick_y,
        library="numpy",
        to_version="2.0.1",
        step="numpy.mean",
        reason="The averaging sums in a different order.",
        confirmed_by="A. Reviewer",
        confirmed_at=datetime.date(2026, 12, 27),
    )

    assert result.structural is None and result.difference == 0.0


def test_the_measure_command_measures_a_module_file(tmp_path, monkeypatch, capsys):
    root, _, items = base._repo(tmp_path, monkeypatch)
    monkeypatch.setattr(licence, "_build_moved_environment", lambda *args: Path(sys.executable))
    command = [
        "measure",
        f"--root={root}",
        f"--module={_corpus(tmp_path, items[base.A])}",
        "--declaration=DECLARATION",
        "--picker=pick_y",
        "--library=numpy",
        "--to-version=2.0.1",
        "--step=numpy.mean",
        "--reason=The averaging sums in a different order.",
        "--confirmed-by=A. Reviewer",
        "--confirmed-at=2026-12-27",
    ]

    code = licence.main(command)

    assert code == 0, capsys.readouterr().err


def test_the_renew_command_renews_the_values_a_module_declares(tmp_path, monkeypatch, capsys):
    """``python -m ...reference_values``: the module runs as ``__main__``, as the command does."""
    root, test_lock, items, _ = _captured(tmp_path, monkeypatch, only=base.A)
    new_lock = _new_lock(tmp_path, test_lock)
    arguments = ["x", "renew", f"--lock={new_lock}", f"--root={root}", f"--module={_corpus(tmp_path, items[base.A])}"]
    monkeypatch.setattr(sys, "argv", arguments)

    with pytest.raises(SystemExit):
        runpy.run_module("hydro_fetch.equivalence.reference_values", run_name="__main__")

    today = rv.load(root, items[base.A], "default", "today")
    assert today.identity.lock_digest == env.read_lock(new_lock).digest, capsys.readouterr().out


def test_renewal_does_not_replace_the_lock_while_a_stored_value_is_not_run(tmp_path, monkeypatch):
    root, test_lock, _, declarations = _captured(tmp_path, monkeypatch)
    new_lock = _new_lock(tmp_path, test_lock)
    before = test_lock.read_bytes()

    outcome = rv.renew(root, new_lock, base._targets({base.A: declarations[base.A]}))

    assert not outcome.applied and test_lock.read_bytes() == before


def test_renewal_can_move_to_the_version_a_tolerance_was_measured_against(tmp_path, monkeypatch):
    root, test_lock, _, declarations = _captured(tmp_path, monkeypatch)
    base._write_tolerances(root, env.read_lock(test_lock).digest, declarations)
    new_lock = _new_lock(tmp_path, test_lock, numpy="2.0.1")

    outcome = rv.renew(root, new_lock, base._targets(declarations), moved=base._moved(2e-7))

    assert outcome.applied, outcome.open


def test_renewal_runs_items_under_the_recorded_calculation_settings(tmp_path, monkeypatch):
    def pick_scheduler(namespace):
        import dask
        import numpy

        return {"scheduler": numpy.array(str(dask.config.get("scheduler", "unset")))}

    root, test_lock, items = base._repo(tmp_path, monkeypatch)
    declaration = base._declaration(items[base.A])
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "old")
    rv.capture_old(root, declaration, pick_scheduler)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    rv.capture_today(root, declaration, pick_scheduler)
    targets = [rv.Expected(declaration, pick_scheduler, "default", "today")]

    outcome = rv.renew(root, _new_lock(tmp_path, test_lock), targets)

    assert outcome.applied, outcome.open
    assert rv.load(root, items[base.A], "default", "today").outputs == {"scheduler": "synchronous"}


def test_a_narrowed_renew_command_does_not_replace_the_lock_past_other_stored_values(tmp_path, monkeypatch):
    root, test_lock, items, _ = _captured(tmp_path, monkeypatch)
    new_lock = _new_lock(tmp_path, test_lock)
    before = test_lock.read_bytes()

    rv.main(["renew", f"--lock={new_lock}", f"--root={root}", f"--module={_corpus(tmp_path, items[base.A])}"])

    assert test_lock.read_bytes() == before


def test_the_renew_command_measures_the_tolerances_of_the_modules_it_discovers(tmp_path, monkeypatch, capsys):
    """Only the moved environment's build is replaced; discovery and the child process are real."""
    root, test_lock, items, _ = _captured(tmp_path, monkeypatch, only=base.A)
    corpus = root / "tests/equivalence/corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    declared = runpy.run_path(str(_corpus(corpus, items[base.A])))["DECLARATION"]
    base._write_tolerances(root, env.read_lock(test_lock).digest, {base.A: declared})
    monkeypatch.setattr(licence, "_build_moved_environment", lambda *args: Path(sys.executable))

    code = rv.main(["renew", f"--lock={_new_lock(tmp_path, test_lock)}", f"--root={root}"])

    assert code == 0, capsys.readouterr().out


def test_the_renew_command_stops_when_the_built_environment_still_differs(tmp_path, monkeypatch):
    """A lock for another machine type never matches; the child must not build and start another child."""
    root, test_lock, _, _ = _captured(tmp_path, monkeypatch, only=base.A)
    new_lock = _new_lock(tmp_path, test_lock)
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [env.Mismatch("machine type", "other", "this")])
    builds: list[Path] = []

    def build(lock, folder):
        builds.append(folder)
        assert len(builds) == 1, "the child built another environment and would start another child"
        return folder / "bin" / "python"

    def run_child(command, *, env, **kwargs):
        with pytest.MonkeyPatch.context() as child:
            child.setattr(os, "environ", dict(env))
            return subprocess.CompletedProcess(command, rv.main(command[3:]))

    monkeypatch.setattr(rv, "_build_renewal_environment", build)
    monkeypatch.setattr(rv.subprocess, "run", run_child)

    assert rv.main(["renew", f"--lock={new_lock}", f"--root={root}"]) == 1
