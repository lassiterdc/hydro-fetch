"""The reviewer's tests of the trial branch: it may be written anew, and only a trial branch is."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import hosts  # noqa: E402

from .test_compare_served import published  # noqa: E402


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A checkout of `work` with one commit, and `git` to ask it."""
    for key in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(key)
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "a")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "a@b")
    path = tmp_path / "repository"
    path.mkdir()

    def git(*arguments: str) -> str:
        done = subprocess.run(["git", *arguments], cwd=path, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    git("init", "--quiet", "--initial-branch=work")
    (path / "kept").write_text("kept\n", encoding="utf-8")
    git("add", "kept")
    git("commit", "--quiet", "--no-verify", "-m", "work of a person")
    return path, git


def test_a_branch_with_other_work_is_not_overwritten(tmp_path, repository):
    path, git = repository
    result, before = published(tmp_path), git("rev-parse", "work")
    with pytest.raises(hosts.HostError):
        hosts.write_branch(result, "work", path)
    assert git("rev-parse", "work") == before
    assert git("status", "--porcelain") == ""


def test_a_trial_branch_is_written_anew_for_the_next_folder(tmp_path, repository):
    path, git = repository
    result = published(tmp_path)
    hosts.write_branch(result, "trial-docs", path)
    (result / "site" / "dev" / "index.html").write_text("damaged", encoding="utf-8")
    hosts.write_branch(result, "trial-docs", path)
    assert git("show", "trial-docs:site/dev/index.html") == "damaged"


def test_a_checked_out_trial_branch_is_left_as_it_is(tmp_path, repository):
    path, git = repository
    result = published(tmp_path)
    before = hosts.write_branch(result, "trial-docs", path)
    git("checkout", "--quiet", "trial-docs")
    (result / "site" / "dev" / "index.html").write_text("damaged", encoding="utf-8")
    with pytest.raises(hosts.HostError):
        hosts.write_branch(result, "trial-docs", path)
    assert git("rev-parse", "trial-docs") == before
    assert git("status", "--porcelain") == ""
