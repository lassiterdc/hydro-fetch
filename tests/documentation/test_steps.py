"""Which blocks of a page are run, and what is refused, on made-up pages and a made-up checkout."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "docs"))

import run_pages  # noqa: E402
import steps  # noqa: E402

SCRIPT = """import argparse
parser = argparse.ArgumentParser()
parser.add_argument("--known")
sub = parser.add_subparsers()
sub.add_parser("show").add_argument("--all", action="store_true")
parser.parse_args()
"""


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, set[str]]:
    files = {"scripts/tool.py": SCRIPT, "scripts/job": "#!/bin/bash\n# job [--purpose TEXT]\nexit 9\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path, set(files)


def read(checkout: tuple[Path, set[str]], text: str) -> steps.Page:
    return steps.read("page.md", text, *checkout)


def block(language: str, code: str, mark: str = "") -> str:
    return f"# Title\n\n{mark}\n```{language}\n{code}\n```\n"


@pytest.mark.parametrize(
    ("language", "code", "mark"),
    [
        ("python", "import hydro_fetch", ""),
        ("python", "import hydro_fetch", "<!-- output: hidden -->"),
        ("bash", "hydro-fetch look", ""),
        ("bash", "python -m hydro_fetch.query.command a b", "<!-- a comment -->"),
        ("bash", "pip install hydro-fetch", ""),
        ("bash", "cd there\nHOME=. python -c 'import hydro_fetch' | head -1", ""),
        ("bash", "cat > x.py <<EOF\ngit = 1\nEOF\nhydro-fetch look", ""),
    ],
)
def test_a_block_that_calls_the_package_is_a_step(checkout, language, code, mark):
    page = read(checkout, block(language, code, mark))
    assert [found.fate for found in page.blocks] == ["step"] and not page.problems


@pytest.mark.parametrize(
    "code",
    [
        "git push -u origin HEAD",
        "git clone https://github.com/a/b.git\ncd b\nuv sync --locked",
        "scripts/job [--purpose TEXT] [COMMIT]",
        "python3 scripts/tool.py --known x",
        "uv run --locked --python 3.13 python scripts/tool.py show --all",
    ],
)
def test_a_checkout_command_that_is_in_order_is_not_a_step(checkout, code):
    page = read(checkout, block("bash", code))
    assert [found.fate for found in page.blocks] == ["checkout"] and not page.problems


@pytest.mark.parametrize(
    ("code", "named"),
    [
        ("python3 scripts/gone.py", "`scripts/gone.py` is not tracked"),
        ("git add scripts/gone.py", "`scripts/gone.py` is not tracked"),
        ("python3 scripts/tool.py --unknown", "does not know the option --unknown"),
        ("uv run python scripts/tool.py show --unknown", "does not know the option --unknown"),
        ("scripts/job --unknown", "does not know the option --unknown"),
        ("git commit -m 'open", "bash cannot read"),
        ("git pull\nhydro-fetch look", "steps and checkout commands"),
    ],
)
def test_a_checkout_command_with_a_fault_is_refused(checkout, code, named):
    assert named in "\n".join(read(checkout, block("bash", code)).problems)


@pytest.mark.parametrize(
    ("language", "code", "mark", "named"),
    [
        ("python", "!pip install x", "", "`!` or `%`"),
        ("python", "%time x()", "", "`!` or `%`"),
        ("sh", "ls", "", "`sh` is refused"),
        ("console", "$ ls", "", "`console` is refused"),
        ("ruby", "puts 1", "", "`ruby` is unknown"),
        ("text", "python run.py", "", "a command stands in a block"),
        ("", "hydro-fetch look", "", "a command stands in a block"),
        ("python", "x = 1", "<!-- by-hand: a, needs: cluster -->", "only before a `bash` block"),
        ("bash", "x", "<!-- by-hand: a, needs: network -->", "cannot need `network`"),
        ("bash", "x", "<!-- by-hand: a -->", "the mark is"),
    ],
)
def test_the_ways_around_the_run_are_refused_with_page_and_line(checkout, language, code, mark, named):
    problems = "\n".join(read(checkout, block(language, code, mark)).problems)
    assert named in problems and "page.md:4:" in problems


def test_an_indented_block_with_a_command_is_refused(checkout):
    assert "a command stands" in "\n".join(read(checkout, "# T\n\n    git push\n").problems)


def test_a_step_by_hand_and_a_mark_before_nothing(checkout):
    page = read(checkout, block("bash", "apptainer exec x", "<!-- by-hand: run-it, needs: cluster -->"))
    assert [(found.fate, found.name) for found in page.blocks] == [("by-hand", "run-it")] and not page.problems
    assert "before no block" in read(checkout, "# T\n\n<!-- output: hidden -->\n\nText.\n").problems[0]


def test_a_typed_result_and_a_value_without_a_step_are_refused(checkout):
    typed = block("python", "print(1)") + "\n```text\n1\n```\n"
    assert "a typed result" in read(checkout, typed).problems[0]
    assert "no `python` step" in read(checkout, "# T\n\nThere are <!-- value: n --> of them.\n").problems[0]
    assert not read(checkout, "# T\n\nWrite `<!-- value: n -->`.\n").problems
    assert not read(checkout, block("python", "print(1)") + "\n## Next\n\n```text\n1\n```\n").problems


def test_an_example_page_without_a_step_is_refused(tmp_path: Path):
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "a.md").write_text("# A\n\n```yaml\na: 1\n```\n", encoding="utf-8")
    with pytest.raises(run_pages.RunError, match=r"a\.md:1: .* an example, and it has no step"):
        run_pages.run(tmp_path, copy, [{"page": "a.md", "example": True}], None, None)
