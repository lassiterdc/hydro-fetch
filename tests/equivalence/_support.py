"""A made-up repository with a legacy tree, for the equivalence tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

LEGACY = "_old_code_to_refactor"


def make_repo(root: Path, files: dict[str, str | bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    write(root, files)
    return root


def write(root: Path, files: dict[str, str | bytes]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
