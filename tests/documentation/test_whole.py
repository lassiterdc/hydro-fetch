"""The code of the pages on opening and comparing products runs and prints what they say."""

from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import hydro_fetch
from hydro_fetch.product import options
from tests.delivery import products

ROOT = Path(__file__).resolve().parents[2]
PAGES = ROOT / "docs" / "python"
_BLOCK = re.compile(r"^```(python|text)\n(.*?)^```$", re.DOTALL | re.MULTILINE)


@pytest.fixture(autouse=True)
def examples(tmp_path, monkeypatch):
    """Make the products the pages read and stand in their folder."""
    registry = products.write_registry(tmp_path)
    monkeypatch.setattr(options, "REGISTRY_PATH", registry)
    products.source(tmp_path / "sewells_point.nc")
    products.source(tmp_path / "first.nc")
    products.source(tmp_path / "second.nc", {"water": [[1.0], [2.0], [3.5]]})
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize("page", ["open-a-product.md", "compare-products.md"])
def test_the_code_of_the_page_prints_what_the_page_says(page: str):
    blocks = _BLOCK.findall((PAGES / page).read_text(encoding="utf-8"))
    code = [text for kind, text in blocks if kind == "python"]
    printed, said = io.StringIO(), "".join(text for kind, text in blocks if kind == "text")
    names: dict[str, object] = {}

    with contextlib.redirect_stdout(printed):
        for block in code:
            exec(compile(block, page, "exec"), names)

    assert code and printed.getvalue() == said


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
        done = subprocess.run(
            [sys.executable, f"scripts/docs/{script}"], cwd=tree, env=environment, capture_output=True, text=True
        )
        assert done.returncode == status, done.stdout + done.stderr

    entry = "function:hydro_fetch.product.container.payload_digest"
    assert [line for line in done.stderr.splitlines() if entry in line and "Unfinished" in line], done.stderr
