"""Reviewer probes of the choice of a version: the made pages of the package and the edges of the passages."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import reference  # noqa: E402
import release_pages  # noqa: E402

from hydro_fetch.equivalence.register import System  # noqa: E402


def systems(*finished: str) -> list[System]:
    names = (
        "query",
        "estate",
        "product",
        "delivery",
        "resampling",
        "acquisition",
        "orchestration",
        "normalization",
        "reduction",
    )
    return [System(name, f"Sentence of {name}.", name in finished) for name in names]


def made(copy: Path, *finished: str) -> dict[str, str]:
    copy.mkdir()
    reference.write(copy, [], True, systems=systems(*finished))
    return {path.relative_to(copy).as_posix(): path.read_text(encoding="utf-8") for path in copy.rglob("*.md")}


def broken_links(pages: dict[str, str]) -> list[str]:
    """Links between made pages that lead to a page that was not made."""
    found = []
    for name, text in pages.items():
        for target in re.findall(r"\]\((?!https?:)([^)#]+\.md)", text):
            path = (Path("/") / name).parent / target
            if str(path.resolve()).lstrip("/") not in pages:
                found.append(f"{name} -> {target}")
    return found


@pytest.mark.parametrize(
    "finished",
    [(), ("query",), ("estate",), ("product",), ("delivery",), ("acquisition", "resampling")],
)
def test_the_made_pages_of_any_choice_lead_only_to_made_pages(tmp_path, finished):
    assert broken_links(made(tmp_path / "copy", *finished)) == []


def test_the_rules_and_the_file_of_an_unfinished_system_go_with_its_fields(tmp_path):
    whole = made(tmp_path / "whole", "query", "estate")
    part = made(tmp_path / "part", "query")
    assert "reference/machine-file.md" in whole and "reference/machine-file.md" not in part
    rules = re.findall(r"^#+ Rule `([^`]+)`", whole["reference/machine-file.md"], re.MULTILINE)
    text = "\n".join(part.values())
    assert [rule for rule in rules if f"rule-{rule}" in text] == []


def choose(root: Path, pages: dict[str, str], finished: str) -> dict[str, str]:
    (root / "docs").mkdir()
    for name, text in pages.items():
        (root / "docs" / name).write_text(text, encoding="utf-8", newline="")
    register = root / "tests" / "equivalence" / "register"
    register.mkdir(parents=True)
    (register / "systems.toml").write_text(
        "".join(
            f'[[system]]\nname = "{name}"\nsentence = "Of {name}."\ncomplete = {str(name == finished).lower()}\n'
            for name in ("query", "delivery")
        ),
        encoding="utf-8",
    )
    return release_pages.choose(root, [{"page": name} for name in pages], "0.2.0").texts


def mark(name: str, system: str) -> str:
    return f"<!-- passage: {name}\nsystem: {system}\nrelies: nothing\nbecause: a test\n-->\n"


def test_an_underlined_title_of_a_left_out_passage_stays_and_limits_stays_without_passages(tmp_path):
    index = f"Start\n=====\n{mark('start', 'delivery')}\nGone.\n\n## Read\n{mark('read', 'query')}\nKept.\n"
    limits = f"# Limits\n{mark('limits', 'delivery')}\nGone too.\n"
    texts = choose(tmp_path, {"index.md": index.replace("\n", "\r\n"), "limits.md": limits}, "query")
    assert texts["index.md"].startswith("Start\n=====\n") and "Gone." not in texts["index.md"]
    assert "Kept." in texts["index.md"]
    assert texts["limits.md"] == "# Limits\n\n## Not in this version\n\n- **delivery**: Of delivery.\n"
