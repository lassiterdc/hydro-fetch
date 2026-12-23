"""Review tests: a profile that is not valid UTF-8 is an unreadable file, not a refused change."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from hydro_fetch.product.profile import PROFILE_PATH, ProfileError, load_profile

ROOT = Path(__file__).resolve().parents[2]
NOT_UTF8 = b'version: "1.0"\n# \xff\n'


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def _gate(profile: Path, *args: str) -> subprocess.CompletedProcess[str]:
    script = ROOT / "scripts" / "check_profile_diff.py"
    return subprocess.run(
        [sys.executable, str(script), "--profile", str(profile), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_gate_exits_two_on_a_current_profile_that_is_not_utf8(tmp_path):
    profile = tmp_path / "profile.yaml"
    profile.write_bytes(NOT_UTF8)
    completed = _gate(profile)
    assert completed.returncode == 2, completed.stderr


def test_gate_exits_two_on_a_base_profile_that_is_not_utf8(tmp_path):
    profile = tmp_path / "profile.yaml"
    profile.write_bytes(NOT_UTF8)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "holiday@example.com")
    _git(tmp_path, "config", "user.name", "Holiday")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    profile.write_bytes(PROFILE_PATH.read_bytes())
    completed = _gate(profile, "--base", base)
    assert completed.returncode == 2, completed.stderr


def test_loader_raises_profile_error_on_a_profile_that_is_not_utf8(tmp_path):
    profile = tmp_path / "profile.yaml"
    profile.write_bytes(NOT_UTF8)
    with pytest.raises(ProfileError):
        load_profile(profile)
