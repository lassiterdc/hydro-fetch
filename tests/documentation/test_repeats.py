"""The sentences that stand twice."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import kinds  # noqa: E402
import repeats  # noqa: E402

SENTENCE = "The request names every file it needs."
DOCSTRING = f"Read a request.\n\nArgs:\n    path: {SENTENCE}\n"


def text(name: str, words: str) -> kinds.Text:
    return kinds.Text("made up", name, words=words)


def found(*texts: kinds.Text) -> list[str]:
    return repeats.repeated(texts, [item.name for item in texts if item.name.startswith("function:")])


def test_a_copy_from_a_docstring_a_page_or_the_readme_fails():
    page = text("docs/a.md", f"Intro here, e.g. this.\n{SENTENCE} More words follow.")
    for other in ("function:f", "docs/b.md", "README.md"):
        words = DOCSTRING if other == "function:f" else f"# Title\n\n- {SENTENCE}\n"
        assert len(found(page, text(other, words))) == 1, other


def test_two_entries_of_the_code_may_share_a_sentence():
    assert found(text("function:f", DOCSTRING), text("function:g", DOCSTRING)) == []


def test_code_blocks_headings_table_heads_and_marks_are_no_sentences():
    page = (
        f"# {SENTENCE}\n\n<!-- passage: a\nsystem: {SENTENCE}\n-->\n\n```text\n{SENTENCE}\n```\n\n"
        f"| {SENTENCE} |\n| --- |\n| Installation |\n"
    )
    assert found(text("docs/a.md", page), text("docs/b.md", page)) == []
