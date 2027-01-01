"""Cases of the review: a held function that goes unlisted, and a passage that goes unread."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import passages  # noqa: E402
import uses  # noqa: E402

from tests.documentation.test_uses import small  # noqa: E402

HELD_ON_SELF = """
class Gate:
    def __init__(self, clock):
        self._clock = clock

    def wait(self):
        return self._clock()
"""


def test_a_function_held_on_self_is_a_call_that_needs_its_row(tmp_path):
    read = uses.Uses(small(tmp_path, core=HELD_ON_SELF), [])
    assert read.read("small.core.Gate").calls == {("small.core.Gate.wait", "self._clock()")}


def test_a_stray_backtick_hides_no_passage_behind_a_heading():
    def mark(name: str) -> str:
        return f"<!-- passage: {name}\nsystem: query\nrelies: nothing\nbecause: x\n-->"

    page = f"# A\n{mark('a')}\nAn odd ` mark.\n# B\n{mark('b')}\nAnother ` one.\n"
    found, problems = passages.read("docs/a.md", page)
    assert (problems, [passage.name for passage in found]) == ([], ["a", "b"])
