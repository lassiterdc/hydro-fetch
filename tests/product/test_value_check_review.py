"""Review tests of the accepted state the check of undeclared value changes compares with."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
import yaml

# The chunk's own test module holds the repository builders; test folders are not packages.
_spec = importlib.util.spec_from_file_location("value_check_helpers", Path(__file__).with_name("test_value_check.py"))
assert _spec is not None and _spec.loader is not None
helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helpers)

ROOT, STATEMENTS = helpers.ROOT, helpers.STATEMENTS
_accepted_repo, _history_repo = helpers._accepted_repo, helpers._history_repo
_commit, _git, _run = helpers._commit, helpers._git, helpers._run


def _resolved_base(workflow: str, repo: Path, tag: str) -> str:
    """Run the workflow step that picks the accepted state of a release tag and return its choice."""
    document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = document["jobs"]["value-versions"]["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "accepted")
    output = repo.parent / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "EVENT_NAME": "push",
        "REF": f"refs/tags/{tag}",
        "REF_NAME": tag,
        "PULL_REQUEST_BASE": "",
        "PUSH_BEFORE": "",
        "GITHUB_OUTPUT": str(output),
    }
    subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=env, check=True, capture_output=True)
    return output.read_text(encoding="utf-8").strip().removeprefix("base=")


@pytest.mark.parametrize("workflow", ["publish.yml", "value-versions.yml"])
def test_a_release_is_compared_with_the_last_version_tag_and_no_other_tag(tmp_path, workflow):
    repo, _ = _accepted_repo(tmp_path)
    _git(repo, "tag", "v1.0.0")
    (repo / "note.txt").write_text("a\n", encoding="utf-8")
    _commit(repo, "work")
    _git(repo, "tag", "checkpoint-before-release")
    (repo / "note.txt").write_text("b\n", encoding="utf-8")
    _commit(repo, "release")
    _git(repo, "tag", "v1.1.0")
    assert _resolved_base(workflow, repo, "v1.1.0") == "v1.0.0"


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
