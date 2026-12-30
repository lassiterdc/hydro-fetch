"""Reviewer's tests of the recapture command and the time zone checks (DR-4, DR-5)."""

from __future__ import annotations

import zoneinfo
from pathlib import Path

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import reference_values as rv

from .test_reference_values import _commit, _recapture_repo, _write_corpus_module
from .test_time_zones import python_zone_source


def _changes(path: Path, item: str, body: str) -> Path:
    path.write_text(f'[[row]]\nitem = "{item}"\nresult = "reviewed"\n{body}\n', encoding="utf-8")
    return path


def _write_two_cases(path: Path, item: str, names: tuple[str, ...]) -> None:
    """A corpus module with one lift whose named cases all give the same output ``y``."""
    cases = ", ".join(f"{name!r}: lr.Case(values, build)" for name in names)
    targets = ", ".join(f'rv.Expected(prepare, picker, "{name}", "today")' for name in names)
    path.write_text(
        "from hydro_fetch.equivalence import lift_runner as lr\n"
        "from hydro_fetch.equivalence import reference_values as rv\n"
        'def values():\n    return {"n": 1}\n'
        'def build(values, folder):\n    return {"n": values["n"]}\n'
        f'@lr.lift("{item}", cases={{{cases}}})\n'
        'def prepare(loaded):\n    return {"n": loaded["n"]}, {}\n'
        'def picker(namespace):\n    return {"y": namespace["y"]}\n'
        f"EXPECTED = [{targets}]\n",
        encoding="utf-8",
    )


def test_a_moved_output_does_not_explain_a_second_gone_output_of_equal_value(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    both = module_path.with_name("both.py")
    _write_two_cases(both, keys[0], ("only", "other"))
    added = _changes(tmp_path / "add.toml", keys[0], 'added = ["other/y"]')
    first = rv.recapture(root, "today", changes=[added], modules=[both], write=True)
    assert first.ok, first.problems
    _commit(root, "two cases")

    # "only" moves to "renamed"; "other" is dropped and no changes file says so.
    after = module_path.with_name("after.py")
    _write_two_cases(after, keys[0], ("renamed",))
    moved = _changes(tmp_path / "move.toml", keys[0], 'moved = ["renamed/y"]')
    outcome = rv.recapture(root, "today", changes=[moved], modules=[after])
    assert not outcome.ok, "the dropped case is named by no changes file"
    assert any("other" in problem for problem in outcome.problems), outcome.problems


def test_listed_compares_a_listed_item_the_corpus_no_longer_declares(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch, names=("a", "b"))
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    _write_corpus_module(module_path, [(keys[0], "a", '{"y": namespace["y"]}')])
    changes = _changes(tmp_path / "list.toml", keys[1], "")
    outcome = rv.recapture(root, "today", changes=[changes], listed=True, modules=[module_path])
    assert not outcome.ok, "the records of the listed item are gone from the corpus and nothing names them"


def test_the_python_zone_source_is_not_tzdata_when_a_zone_folder_is_read_first(tmp_path):
    (tmp_path / "EST").write_bytes(b"")
    previous = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(tmp_path)])
    try:
        assert python_zone_source() != "tzdata"
    finally:
        zoneinfo.reset_tzpath(previous)


def test_a_move_listed_by_both_names_explains_only_one_gone_output(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    both = module_path.with_name("both.py")
    _write_two_cases(both, keys[0], ("alpha", "zulu"))
    added = _changes(tmp_path / "add.toml", keys[0], 'added = ["alpha/y", "zulu/y"]\nremoved = ["only/y"]')
    first = rv.recapture(root, "today", changes=[added], modules=[both], write=True)
    assert first.ok, first.problems
    _commit(root, "two cases")

    # "zulu" moves to "renamed", listed by its old and new name; "alpha" is dropped and not listed.
    after = module_path.with_name("after.py")
    _write_two_cases(after, keys[0], ("renamed",))
    moved = _changes(tmp_path / "move.toml", keys[0], 'moved = ["zulu/y", "renamed/y"]')
    outcome = rv.recapture(root, "today", changes=[moved], modules=[after])
    assert any("alpha" in problem for problem in outcome.problems), (
        f"the one new place explained both gone outputs: {outcome.problems}"
    )


def test_a_move_listed_by_both_names_leaves_an_equal_added_case_to_added(tmp_path, monkeypatch):
    root, module_path, keys = _recapture_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")
    before = module_path.with_name("before.py")
    _write_two_cases(before, keys[0], ("zulu",))
    added = _changes(tmp_path / "add.toml", keys[0], 'added = ["zulu/y"]\nremoved = ["only/y"]')
    first = rv.recapture(root, "today", changes=[added], modules=[before], write=True)
    assert first.ok, first.problems
    _commit(root, "one case")

    # "zulu" moves to "renamed", and "alpha" of the same value is new; every name is listed.
    after = module_path.with_name("after.py")
    _write_two_cases(after, keys[0], ("alpha", "renamed"))
    listed = _changes(tmp_path / "move.toml", keys[0], 'added = ["alpha/y"]\nmoved = ["zulu/y", "renamed/y"]')
    outcome = rv.recapture(root, "today", changes=[listed], modules=[after])
    assert outcome.ok, outcome.problems
