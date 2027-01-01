"""Reviewer case: what readers do not see does not void a reading."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import reading  # noqa: E402

MARK = "<!-- passage: guide\nsystem: query\nrelies: nothing\nbecause: a test\n-->\n"
# The same mark, its reason wrapped onto a second line.
LONGER_MARK = MARK.replace("because: a test", "because: a\n  test")


def test_a_mark_that_takes_one_more_line_keeps_the_reading(tmp_path):
    root = tmp_path / "root"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "pages.yaml").write_text("- {page: index.md, title: Home}\n", encoding="utf-8")
    page = root / "docs" / "index.md"
    page.write_text(f"# Start\n{MARK}\nRead it.\n", encoding="utf-8")
    before = reading.write_pages(root, tmp_path / "before")
    page.write_text(f"# Start\n{LONGER_MARK}\nRead it.\n", encoding="utf-8")
    assert reading.write_pages(root, tmp_path / "after") == before
