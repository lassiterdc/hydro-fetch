"""Reviewer's tests: the run agrees with the table about which items are registered."""

from __future__ import annotations

import pytest

from hydro_fetch.equivalence import red_on_arrival as red

from .._support import LEGACY
from .test_red_on_arrival import KEY_A, KEY_B, _base_repo, _real_corpus, _run_pytest, _table

HEADER = "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
TWO_FILES = {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 1\n"}
FOUR_FILES = {f"{LEGACY}/{name}.py": "y = x + 1\n" for name in ("a", "b", "c", "d")}


def _function(key: str, name: str, offset: int = 1) -> str:
    return f'@entry("{key}")\ndef {name}(inputs):\n    return {{"y": inputs["x"] + {offset}}}\n\n'


def test_a_double_entry_with_one_function_name_is_an_error(tmp_path):
    root, _ = _base_repo(tmp_path)
    _table(root, HEADER + _function(KEY_A, "compute", 5) + _function(KEY_A, "compute", 1))
    with pytest.raises(red.TableError, match="double entry"):
        red.read_table(root, "fitness")


def test_a_reused_function_name_does_not_drop_an_entry(tmp_path):
    root, _ = _base_repo(tmp_path, TWO_FILES)
    _table(root, HEADER + _function(KEY_A, "compute") + _function(KEY_B, "compute"))
    try:
        table = red.read_table(root, "fitness")
    except red.TableError:
        return
    assert set(table.entries) == {(KEY_A, ()), (KEY_B, ())}


def test_stacked_entries_do_not_drop_one(tmp_path):
    root, _ = _base_repo(tmp_path, TWO_FILES)
    _table(root, HEADER + f'@entry("{KEY_A}")\n' + _function(KEY_B, "compute"))
    try:
        table = red.read_table(root, "fitness")
    except red.TableError:
        return
    assert set(table.entries) == {(KEY_A, ()), (KEY_B, ())}


def test_a_quoted_key_in_a_table_comment_still_waits(tmp_path):
    root, _ = _base_repo(tmp_path, FOUR_FILES)
    _table(root, HEADER + _function(KEY_A, "right") + f'# "{KEY_B}" is not ported yet\n')
    _real_corpus(root)
    done = _run_pytest(root, "tests/equivalence/corpus/fitness.py")
    report = red.RunReport.read(red.report_path(root))
    # a passes, b and c wait, d fails on its old side.
    assert report.systems["fitness"]["waiting"] == 2, done.stdout
    assert report.systems["fitness"]["failed"] == 0, done.stdout


def test_an_entry_whose_key_is_built_from_a_constant_runs(tmp_path):
    root, _ = _base_repo(tmp_path, FOUR_FILES)
    _table(
        root,
        HEADER + f'LEGACY = "{LEGACY}"\n\n@entry(f"{{LEGACY}}/a.py:1-1")\n'
        'def right(inputs):\n    return {"y": inputs["x"] + 1}\n',
    )
    _real_corpus(root)
    done = _run_pytest(root, "tests/equivalence/corpus/fitness.py")
    report = red.RunReport.read(red.report_path(root))
    assert report.systems["fitness"]["passed"] == 1, done.stdout


def test_a_name_selection_does_not_remove_the_void_item(tmp_path, monkeypatch):
    root, _ = _base_repo(tmp_path, FOUR_FILES)
    _real_corpus(root)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_right")
    done = _run_pytest(root, "tests/equivalence/corpus/fitness.py", mode="mismatch")
    assert "VOID" in done.stdout, done.stdout


HELPER = """\
import functools


def existing(inputs):
    return {"y": inputs["x"] + 1}


def traced(function):
    @functools.wraps(function)
    def wrapper(inputs):
        return function(inputs)

    return wrapper
"""


def test_an_entry_for_an_imported_function_is_not_dropped(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    # retrofit=True registers code that already exists, so it is imported, not redefined.
    root, _ = _base_repo(tmp_path)
    (tmp_path / "_review_existing.py").write_text(HELPER, encoding="utf-8")
    _table(
        root,
        HEADER + f'from _review_existing import existing\n\nentry("{KEY_A}", retrofit=True)(existing)\n',
    )
    assert KEY_A in red.read_table(root, "fitness")


def test_an_entry_over_a_wrapping_decorator_is_not_dropped(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    root, _ = _base_repo(tmp_path)
    (tmp_path / "_review_decorator.py").write_text(HELPER, encoding="utf-8")
    _table(
        root,
        HEADER + "from _review_decorator import traced\n\n"
        f'@entry("{KEY_A}")\n@traced\ndef compute(inputs):\n    return {{"y": inputs["x"] + 1}}\n',
    )
    assert KEY_A in red.read_table(root, "fitness")


def test_an_entry_in_another_systems_table_is_an_error_even_with_no_test_of_that_system(tmp_path):
    root, _ = _base_repo(tmp_path, FOUR_FILES, systems=("fitness", "delivery"))
    _table(root, HEADER + _function(KEY_A, "right"), system="delivery")
    _real_corpus(root)
    done = _run_pytest(root, "tests/equivalence/corpus/fitness.py")
    assert "belongs to system 'fitness', not 'delivery'" in done.stdout, done.stdout


def test_a_broken_table_of_a_system_with_no_test_fails_the_run(tmp_path):
    root, _ = _base_repo(tmp_path, FOUR_FILES, systems=("fitness", "delivery"))
    _table(root, 'raise RuntimeError("table exploded")\n', system="delivery")
    _real_corpus(root)
    done = _run_pytest(root, "tests/equivalence/corpus/fitness.py")
    report = red.RunReport.read(red.report_path(root))
    assert report.systems["delivery"]["failed"] == 1, done.stdout
    assert "table exploded" in done.stdout, done.stdout
