"""Reviewer's tests of stored reference values (DR-4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import reference_values as rv

from .._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"


def _empty_values():
    return {}


def _empty_build(values, folder):
    return {}


def _folder_build(values, folder):
    return str(folder)


def _pick_y(namespace):
    return {"y": namespace["y"]}


def _pick_generator(namespace):
    return {"y": (item for item in [namespace["y"]])}


def _prepare_empty(loaded):
    return {}


def _prepare_folder(loaded):
    return {"folder": loaded}


def _case(source: str, tmp_path: Path, build=_empty_build, prepare=_prepare_empty):
    whole = f"{A}:1-{len(source.splitlines())}"
    root = make_repo(tmp_path, {A: source})
    es.write(root, [whole])
    declaration = lr.Declaration(
        item=whole,
        supporting=(),
        cases={"default": lr.Case(_empty_values, build)},
        adapted=False,
        prepare=prepare,
    )
    return root, declaration


def _claim_environment(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make the running interpreter pass as the named environment, so only the behaviour under test decides."""
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, name)
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [])


def test_unseeded_global_random_values_are_not_written(tmp_path, monkeypatch):
    _claim_environment(monkeypatch, "test")
    root, declaration = _case("import numpy as np\ny = np.random.random()\n", tmp_path)

    with pytest.raises(rv.ReferenceValueError, match="differ"):
        rv.capture_today(root, declaration, _pick_y)

    assert not rv.record_path(root, declaration.item, "default", "today").exists()


def test_a_text_that_cannot_run_is_marked_even_when_the_error_names_the_temporary_folder(tmp_path, monkeypatch):
    _claim_environment(monkeypatch, "old")
    root, declaration = _case(
        "y = open(folder + '/absent').read()\n", tmp_path, build=_folder_build, prepare=_prepare_folder
    )

    stored = rv.capture_old(root, declaration, _pick_y)

    assert stored.error is not None and "FileNotFoundError" in stored.error


def test_a_text_that_ran_is_not_marked_unverified_when_its_output_cannot_be_sent(tmp_path, monkeypatch):
    _claim_environment(monkeypatch, "old")
    root, declaration = _case("y = 1\n", tmp_path)

    with pytest.raises(ValueError):
        rv.capture_old(root, declaration, _pick_generator)

    assert not rv.record_path(root, declaration.item, "default", "old").exists()


def test_capture_refuses_an_interpreter_that_does_not_match_the_lock(tmp_path, monkeypatch):
    lock = env.read_lock(env.lock_path("test"))
    other = tmp_path / "lock.txt"
    other.write_text(
        f"# python: {lock.python}\n# machine: {lock.machine}\nnot-installed-anywhere==1.0\n", encoding="utf-8"
    )
    monkeypatch.setattr(env, "LOCK_PATHS", {**env.LOCK_PATHS, "test": other})
    root, declaration = _case("y = 1\n", tmp_path / "repo")

    with pytest.raises(ValueError):
        rv.capture_today(root, declaration, _pick_y)

    assert not rv.record_path(root, declaration.item, "default", "today").exists()
