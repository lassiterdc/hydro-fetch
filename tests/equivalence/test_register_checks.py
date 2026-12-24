from __future__ import annotations

import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import register_checks as rc
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from ._support import LEGACY, make_repo, write

A = f"{LEGACY}/a.py"
FILE = f"tests/equivalence/register/{A}.toml"


def _row(root, **changes):
    values = {
        "lines": "[1, 2]",
        "digest": f'"{label(RULE, cut_range(root, A, 1, 2))}"',
        "verdict": '"scope-in"',
        "reason": '"adds"',
        "system": '"reduction"',
        "obvious": '"it is a sum"',
        "commented": '[{lines = [2, 2], treatment = "dropped"}]',
    }
    values.update(changes)
    return "[[item]]\n" + "".join(f"{name} = {v}\n" for name, v in values.items() if v is not None)


@pytest.fixture
def root(tmp_path):
    return make_repo(
        tmp_path,
        {A: "x = 1\n# y = f(x)\n", "tests/equivalence/register/systems.toml": '[[system]]\nname = "reduction"\n'},
    )


def check(root, *rows):
    write(root, {FILE: f'legacy_file = "{A}"\n' + "".join(rows)})
    return rc.check(root)


def test_a_complete_register_is_clean(root):
    assert isinstance(check(root, _row(root)), cr.Clean)


@pytest.mark.parametrize(
    ("changes", "word"),
    [
        ({"lines": "[1, 1]", "commented": "[]"}, "names no item"),
        ({"digest": '"x"'}, "digest"),
        ({"verdict": '"keep"'}, "unknown verdict"),
        ({"system": '"nowhere"'}, "unknown system"),
        ({"reason": '""'}, "empty reason"),
        ({"obvious": '" "'}, "neither"),
        ({"obvious": None, "gate": '{date = "", quote = "yes"}'}, "neither"),
        ({"verdict": '"scope-out"'}, "with no approval"),
        ({"commented": "[]"}, "missing from the row"),
        ({"commented": '[{lines = [1, 1], treatment = "kept"}, {lines = [2, 2], treatment = "kept"}]'}, "not found"),
    ],
)
def test_each_finding(root, changes, word):
    assert word in " | ".join(check(root, _row(root, **changes)).findings)


def test_scope_out_with_destination_is_counted_open(root):
    out = {
        "verdict": '"scope-out"',
        "gate": '{date = "2026-01-01", quote = "yes"}',
        "destination": '{project = "p", member = true, record = "r", commit = "c", blocking = "", date = "d"}',
    }
    assert check(root, _row(root, **out)).figures["open"] == 1
    del out["destination"]
    assert "destination" in check(root, _row(root, **out)).findings[0]


def test_missing_file_row_and_duplicate(root):
    assert "no register file" in rc.check(root).findings[0]
    assert "no row" in check(root).findings[0]
    assert "2 rows" in check(root, _row(root), _row(root)).findings[0]
    assert "no item" in rc.check(root, enumeration=[]).findings[0]


def test_a_comment_line_inside_a_string_is_not_commented_code():
    assert rc.commented_code(['s = """', "# x = load()", '"""', "# y = f(s)"]) == {4}


def test_a_byte_order_mark_does_not_hide_strings(root):
    write(root, {A: '\ufeffs = """\n# y = f(s)\n"""\n'})
    write(root, {FILE: f'legacy_file = "{A}"\n'})
    assert not any("commented-out" in line for line in rc.check(root).findings)
    assert not any("commented-out" in line for line in rc.check(root).findings)
