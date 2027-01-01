"""The list of changes of the made pages between two commits."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import changes  # noqa: E402

OPTIONS = "src/hydro_fetch/product/options.yaml"


def git(root: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=", *args]
    return subprocess.run(command, cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "c")
    return git(root, "rev-parse", "HEAD")


def lines(report: Path) -> list[str]:
    return [line for line in report.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]


def test_one_changed_default_is_one_line_and_two_commits_give_the_same_text_again(tmp_path):
    root = tmp_path / "repo"
    for name in git(ROOT, "ls-files", "--", "src", "scripts", "pyproject.toml").splitlines():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    git(root, "init", "-q")
    base = commit(root)
    text = (root / OPTIONS).read_text(encoding="utf-8")
    assert "default: " in text
    before, _, after = text.partition("default: 10\n")
    assert after, "the registry has no default of 10 to change"
    (root / OPTIONS).write_text(before + "default: 25\n" + after, encoding="utf-8")
    head = commit(root)

    first = changes.write(root, base, head)
    found = lines(first)
    assert len(found) == 1
    assert "reference/method-choices.md" in found[0] and "`10`" in found[0] and "`25`" in found[0]
    same = first.read_text(encoding="utf-8")

    (root / "note").write_text("third", encoding="utf-8")
    commit(root)
    assert changes.write(root, base, head).read_text(encoding="utf-8") == same


def test_a_base_without_the_reference_script_has_no_made_pages():
    before = {}
    after = {"reference/record.md": "# Record\n"}
    assert changes.difference(before, after) == ["- reference/record.md: new page"]
