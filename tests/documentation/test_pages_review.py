"""A command that a page gives for the site gets as far as a build that can pass."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402


def test_the_build_command_of_the_installation_page_names_a_wheel(monkeypatch: pytest.MonkeyPatch):
    """The pages have steps, so a build of the site without a wheel is refused."""
    page = (ROOT / "docs" / "installation.md").read_text(encoding="utf-8")
    commands = [line for line in page.splitlines() if "python scripts/docs/build.py" in line]
    asked: list[dict] = []
    monkeypatch.setattr(build, "find_wheel", lambda folder: folder / "hydro_fetch.whl")
    monkeypatch.setattr(build, "build", lambda **kwargs: asked.append(kwargs) or ROOT / "build" / "docs" / "site")

    for command in commands:
        arguments = shlex.split(command.split("scripts/docs/build.py", 1)[1])
        assert build.main(arguments) == 0

    assert all(call["wheel"] is not None or not call["steps"] for call in asked)
