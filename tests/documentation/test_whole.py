"""Checks of the whole tree that the run of the pages does not give."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import hydro_fetch

ROOT = Path(__file__).resolve().parents[2]


def test_the_sample_function_of_the_template_is_gone():
    assert not hasattr(hydro_fetch, "hello")


def copy_of_the_tree(target: Path) -> Path:
    """Copy the tracked files and the fetched programs of the checks, as a checkout of its own."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
    for name in filter(None, listed.stdout.split("\0")):
        if (ROOT / name).is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target / name)
    if (ROOT / "build" / "tools").is_dir():
        shutil.copytree(ROOT / "build" / "tools", target / "build" / "tools")
    for command in (["init", "--quiet"], ["add", "--all"]):
        subprocess.run(["git", *command], cwd=target, check=True)
    return target


def test_unfinished_text_in_a_docstring_is_found_and_names_its_entry(tmp_path: Path):
    tree = copy_of_the_tree(tmp_path / "tree")
    module = tree / "src" / "hydro_fetch" / "product" / "container.py"
    first = '"""Return the sha256 of the logical payload of the artifact at `path`.'
    source = module.read_text(encoding="utf-8")
    assert source.count(first) == 1
    module.write_text(source.replace(first, f"{first}\n\n    TODO"), encoding="utf-8")
    environment = {**os.environ, "PYTHONPATH": str(tree / "src")}

    for script, status in (("build.py", 0), ("text_check.py", 1)):
        options = ["--without-steps"] if script == "build.py" else []
        done = subprocess.run(
            [sys.executable, f"scripts/docs/{script}", *options],
            cwd=tree,
            env=environment,
            capture_output=True,
            text=True,
        )
        assert done.returncode == status, done.stdout + done.stderr

    entry = "function:hydro_fetch.product.container.payload_digest"
    assert [line for line in done.stderr.splitlines() if entry in line and "Unfinished" in line], done.stderr
