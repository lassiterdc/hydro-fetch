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


def load_check():
    spec = importlib.util.spec_from_file_location("check_under_review", ROOT / "scripts" / "check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    return check


def test_the_step_docs_runs_every_part_and_fails_when_one_failed(monkeypatch):
    monkeypatch.delenv("GITHUB_REF", raising=False)
    check = load_check()
    ran = []

    def fail_the_first(*command):
        ran.append(command)
        if len(ran) == 1:
            raise check.StepError("the first part failed")

    monkeypatch.setattr(check, "uv", fail_the_first)
    with pytest.raises(check.StepError, match="the first part failed"):
        check.docs(argparse.Namespace(files="dist"))
    parts = ["tests/documentation", "build.py", "build.py", "kinds.py"]
    parts += ["text_check.py", "repeats.py", "review.py", "changes.py"]
    named = [next(word for word in command if word.startswith(("tests/", "scripts/"))) for command in ran]
    assert [name.removeprefix("scripts/docs/") for name in named] == parts


def docs_parts(monkeypatch, check, files):
    """The commands the step `docs` starts."""
    ran = []
    monkeypatch.setattr(check, "uv", lambda *command: ran.append(command))
    monkeypatch.setattr(check, "accepted_base", lambda: None)
    check.docs(argparse.Namespace(files=files))
    return ran


def builds(ran):
    return [
        command[command.index("scripts/docs/build.py") + 1 :] for command in ran if "scripts/docs/build.py" in command
    ]


@pytest.mark.parametrize("tag", ["v0.2.0", "v0.2.0rc1"])
def test_on_a_version_tag_the_site_is_built_once_and_for_that_version(monkeypatch, tag):
    monkeypatch.setenv("GITHUB_REF", f"refs/tags/{tag}")
    ran = docs_parts(monkeypatch, load_check(), "dist")
    assert builds(ran) == [("--files", "dist", "--version", tag)]


def test_off_a_tag_the_development_copy_is_built_and_the_release_only_reported(monkeypatch):
    monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    ran = docs_parts(monkeypatch, load_check(), "dist")
    assert builds(ran) == [("--files", "dist"), ("--report-release",)]


def test_on_github_a_missing_wheel_fails_and_none_is_built(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("GITHUB_REF", raising=False)
    check = load_check()
    monkeypatch.setattr(check, "build_package", lambda *_: pytest.fail("a wheel was built"))
    ran = []
    monkeypatch.setattr(check, "uv", lambda *command: ran.append(command))
    monkeypatch.setattr(check, "accepted_base", lambda: None)
    with pytest.raises(check.StepError, match="--files"):
        check.docs(argparse.Namespace(files=None))
    assert builds(ran) == [("--report-release",)]


def test_on_a_laptop_the_step_builds_the_wheel_it_runs(monkeypatch):
    monkeypatch.delenv("GITHUB_REF", raising=False)
    check = load_check()
    built = []
    monkeypatch.setattr(check, "build_package", lambda folder, *options: built.append((str(folder), options)))
    ran = docs_parts(monkeypatch, check, None)
    ((folder, options),) = built
    assert options == ("--wheel",) and builds(ran)[0] == ("--files", folder)
