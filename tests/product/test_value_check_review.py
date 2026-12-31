"""Review tests of the accepted state the check of undeclared value changes compares with."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

# The chunk's own test module holds the repository builders; test folders are not packages.
_spec = importlib.util.spec_from_file_location("value_check_helpers", Path(__file__).with_name("test_value_check.py"))
assert _spec is not None and _spec.loader is not None
helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helpers)

ROOT, STATEMENTS = helpers.ROOT, helpers.STATEMENTS
_accepted_repo, _history_repo = helpers._accepted_repo, helpers._history_repo
_commit, _git, _run = helpers._commit, helpers._git, helpers._run


def _resolved_base(repo: Path, tag: str, monkeypatch) -> str:
    """Ask the check command for the accepted state of a release tag."""
    spec = importlib.util.spec_from_file_location("check_command", ROOT / "scripts/check.py")
    assert spec is not None and spec.loader is not None
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    monkeypatch.setattr(check, "ROOT", repo)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setenv("GITHUB_REF", f"refs/tags/{tag}")
    return check.accepted_base()


def test_a_release_is_compared_with_the_last_version_tag_and_no_other_tag(tmp_path, monkeypatch):
    repo, _ = _accepted_repo(tmp_path)
    _git(repo, "tag", "v1.0.0")
    (repo / "note.txt").write_text("a\n", encoding="utf-8")
    _commit(repo, "work")
    _git(repo, "tag", "checkpoint-before-release")
    (repo / "note.txt").write_text("b\n", encoding="utf-8")
    _commit(repo, "release")
    _git(repo, "tag", "v1.1.0")
    assert _resolved_base(repo, "v1.1.0", monkeypatch) == "v1.0.0"


@pytest.mark.parametrize("content", ["", "null\n"])
def test_an_empty_statement_file_at_the_accepted_commit_cannot_be_read(tmp_path, capsys, content):
    repo, _ = _accepted_repo(tmp_path)
    good = (repo / STATEMENTS).read_text(encoding="utf-8")
    (repo / STATEMENTS).write_text(content, encoding="utf-8")
    emptied = _commit(repo, "empties the statement file")
    (repo / STATEMENTS).write_text(good, encoding="utf-8")
    code, output = _run(capsys, repo, "--base", emptied)
    assert code == 2, output


def test_the_second_commit_of_the_history_passes_as_the_first_run(tmp_path, capsys):
    repo, first, second, _ = _history_repo(tmp_path)
    _git(repo, "checkout", "-q", second)
    code, output = _run(capsys, repo, "--base", first)
    assert code == 0, output
