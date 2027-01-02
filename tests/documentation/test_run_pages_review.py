"""Text that is in order and that the reading of the pages must not refuse."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "docs"))

import run_pages  # noqa: E402
import steps  # noqa: E402

RUNNER = """import argparse
parser = argparse.ArgumentParser()
parser.add_argument("--old", action="store_true")
parser.add_argument("args", nargs=argparse.REMAINDER)
parser.parse_args()
"""


def test_an_option_after_two_hyphens_belongs_to_the_command_that_the_script_starts(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "runner.py").write_text(RUNNER, encoding="utf-8")
    text = "# T\n\n```bash\npython3 scripts/runner.py --old -- -m some.module --tag vVERSION\n```\n"
    page = steps.read("page.md", text, tmp_path, {"scripts/runner.py"})
    assert [block.fate for block in page.blocks] == ["checkout"]
    assert page.problems == []


def test_the_number_of_a_list_item_is_not_a_typed_result(tmp_path: Path):
    text = "# T\n\n```python\nprint(1)\n```\n\n1. Open the file.\n2. Read 1 value.\n"
    page = steps.read("page.md", text, tmp_path, set())
    problems = run_pages._typed_numbers("page.md", page, text.split("\n"), {1: {"1"}})
    # The number in the text of the second item is a typed result; the marker of the first is none.
    assert [problem.split(": ")[0] for problem in problems] == ["page.md:8"]
