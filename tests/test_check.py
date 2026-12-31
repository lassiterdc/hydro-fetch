"""What scripts/check.py refuses, and what the workflow that calls it builds and keeps."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check", ROOT / "scripts/check.py")
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def git(root: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(command, cwd=root, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An empty repository in the place of this one, with nothing from a surrounding hook or workflow."""
    for name in list(os.environ):
        if name.startswith(("GIT_", "GITHUB_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    git(tmp_path, "init", "-q", "-b", "develop")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    return tmp_path


def commit(root: Path, name: str) -> str:
    git(root, "commit", "-q", "--allow-empty", "-m", name)
    return git(root, "rev-parse", "HEAD")


def test_one_job_builds_the_package_files_and_stores_them_and_one_job_needs_all():
    jobs = yaml.safe_load((ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8"))["jobs"]
    builds = ("check.py package", "check_package.py", "uv build", "-m build")
    building = [
        name
        for name, job in jobs.items()
        if any(word in step.get("run", "") for step in job["steps"] for word in builds)
        or "package" in job.get("strategy", {}).get("matrix", {}).get("step", [])
    ]
    assert building == ["package"]
    steps = jobs["package"]["steps"]
    assert any(step.get("run") == "python3 scripts/check.py package --output dist" for step in steps)
    stored = next(step["with"] for step in steps if "upload-artifact" in step.get("uses", ""))
    assert stored["path"] == "dist/" and stored["if-no-files-found"] == "error" and stored["retention-days"] == 90
    assert set(jobs["checks-passed"]["needs"]) == set(jobs) - {"checks-passed"}


def test_the_package_step_hands_the_folder_to_the_package_check(monkeypatch):
    commands = []
    monkeypatch.setattr(check, "run", lambda *command: commands.append(command[1:]))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert check.main(["package", "--output", "dist"]) == 0
    assert commands == [("scripts/check_package.py", "--output", "dist")]


def test_a_step_with_nothing_to_look_at_fails(repo, capsys):
    commit(repo, "empty")
    assert check.main(["style"]) == 1
    assert "no Python file" in capsys.readouterr().out
    assert check.main(["history"]) == 1
    assert "no release tag" in capsys.readouterr().out


def test_a_missing_hook_is_reported(repo, capsys):
    commit(repo, "start")
    check.report_missing_hook()
    assert "git config core.hooksPath .githooks" in capsys.readouterr().out
    git(repo, "config", "core.hooksPath", ".githooks")
    check.report_missing_hook()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "command",
    ["pip install pytest", "apt-get -y install jq", "uv --quiet add x", "uv run --with pyyaml python x.py"],
)
def test_a_workflow_that_names_a_library_is_refused(repo, command):
    workflows = repo / ".github/workflows"
    workflows.mkdir(parents=True)
    (workflows / "a.yml").write_text(f"    - run: {command}\n", encoding="utf-8")
    with pytest.raises(check.StepError, match="a.yml:1"):
        check.check_workflows()


def test_the_workflows_of_this_repository_name_no_library():
    check.check_workflows()


def test_on_develop_the_last_release_has_to_be_in_the_history(repo, monkeypatch, capsys):
    commit(repo, "start")
    git(repo, "tag", "v0.1.0")
    git(repo, "checkout", "-q", "-b", "main")
    commit(repo, "release")
    git(repo, "tag", "v0.2.0")
    git(repo, "checkout", "-q", "develop")
    git(repo, "tag", "v0.3.0rc1")  # a trial does not stand for the last release
    assert check.main(["history"]) == 1
    assert "v0.2.0 is not part" in capsys.readouterr().out
    git(repo, "checkout", "-q", "--detach")
    monkeypatch.setenv("GITHUB_BASE_REF", "develop")  # a pull request into `develop`
    assert check.main(["history"]) == 1
    git(repo, "merge", "-q", "--ff-only", "main")
    assert check.main(["history"]) == 0


def test_the_commit_to_compare_with(repo, tmp_path, monkeypatch):
    first = commit(repo, "one")
    git(repo, "tag", "v1.0.0")
    git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    commit(repo, "two")
    git(repo, "tag", "checkpoint")
    git(repo, "tag", "v1.1.0rc1")  # a trial is not what a release is compared with
    commit(repo, "three")
    git(repo, "tag", "v1.1.0")
    assert check.accepted_base() == first  # on a laptop: what `origin` already has
    event = tmp_path / "event.json"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    event.write_text('{"pull_request": {"base": {"sha": "abc"}}}', encoding="utf-8")
    assert check.accepted_base() == "abc"
    event.write_text('{"before": "def"}', encoding="utf-8")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    assert check.accepted_base() == "def"
    monkeypatch.setenv("GITHUB_REF", "refs/tags/v1.1.0")
    assert check.accepted_base() == "v1.0.0"
