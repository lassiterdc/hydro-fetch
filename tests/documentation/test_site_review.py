"""The reviewer's cases for the build of the site and the step `docs`."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import site_check  # noqa: E402


def test_inline_code_of_three_backticks_at_the_start_of_a_line_hides_no_later_form():
    # CommonMark: a backtick fence cannot hold a backtick after it, so this line is inline code.
    text = "```uv run``` starts it.\n\n!!! note\n    Text.\n"
    assert build.special_forms(text) == ["line 3: a note of one site program (`!!!`)"]


def test_inline_code_of_three_backticks_does_not_keep_the_marks_of_later_passages():
    text = "```uv run``` starts it.\n\n<!-- passage: start -->\n"
    assert "passage" not in build.FENCE_OR_MARK.sub(lambda match: match["code"] or "", text)


@pytest.mark.parametrize(
    "link",
    [
        "https://github.com/Lassiterdc/Hydro-Fetch/blob/develop/README.md",
        "https://github.com/lassiterdc/hydro-fetch/blame/develop/README.md",
    ],
)
def test_a_link_to_our_code_on_a_branch_is_found_however_it_is_written(link):
    assert site_check._branch_of_own_code(link) == "develop"


def test_the_step_docs_runs_every_part_and_fails_when_one_failed(monkeypatch):
    spec = importlib.util.spec_from_file_location("check_under_review", ROOT / "scripts" / "check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    ran = []

    def fail_the_first(*command):
        ran.append(command)
        if len(ran) == 1:
            raise check.StepError("the first part failed")

    monkeypatch.setattr(check, "uv", fail_the_first)
    with pytest.raises(check.StepError, match="the first part failed"):
        check.docs(argparse.Namespace())
    parts = ["tests/documentation", "kinds.py", "build.py", "text_check.py", "repeats.py", "review.py", "changes.py"]
    named = [next(word for word in command if word.startswith(("tests/", "scripts/"))) for command in ran]
    assert [name.removeprefix("scripts/docs/") for name in named] == parts
