"""Reviewer cases: what `show` says while the check waits for a decision, and calls of a script."""

from __future__ import annotations

from tests.documentation.test_review import HELPERS, SEEN, WHO, review, small, written


def test_show_names_a_new_function_further_down_that_the_check_waits_for(tmp_path):
    written(tmp_path)
    helpers = HELPERS.replace("return value", "return deepest(value)") + "\n\ndef deepest(value):\n    return value\n"
    one = small(tmp_path, helpers=helpers)
    one.decide(["small.helpers.deeper"], behaviour="same", evidence="the tests", **WHO)
    one = small(tmp_path, helpers=helpers)
    assert any("small.helpers.deepest" in line for line in one.check()[0])

    assert "small.helpers.deepest" in one.show()


def test_a_confirmation_leaves_the_new_function_to_be_decided(tmp_path):
    written(tmp_path)
    helpers = HELPERS.replace("return value", "return deepest(value)") + "\n\ndef deepest(value):\n    return value\n"
    small(tmp_path, helpers=helpers).confirm(("docs/a.md", "a", "function:small.core.root"), **SEEN)

    problems = small(tmp_path, helpers=helpers).check()[0]

    assert any(line.startswith("small.helpers.deeper: changed further down") for line in problems), problems


def test_a_row_for_a_call_inside_a_function_of_a_script_is_found(tmp_path):
    script = "def main(chosen):\n    chosen()\n"
    written(tmp_path)
    (tmp_path / "tool.py").write_text(script, encoding="utf-8")
    row = {"in": "tool.py.main", "call": "chosen()", "from_caller": "handed in"}
    read = review.uses.Uses(small(tmp_path).sources, [row])
    assert read.follow([review.reference.Root("tool.py", script)]).unlisted == []

    assert read.stale_rows() == []
