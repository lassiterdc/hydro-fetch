"""The passages of the written pages and their marks."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import passages  # noqa: E402
import uses  # noqa: E402

SYSTEMS = {"delivery", "product", "query"}


def mark(name: str, body: str = "system: delivery\nrelies: nothing\nbecause: an example") -> str:
    return f"<!-- passage: {name}\n{body}\n-->"


def test_a_passage_is_a_heading_of_any_level_and_its_text():
    page = "\n".join(
        [
            mark("top", "system: query\nneeds: [product]\nrelies: [rule:one-source]"),
            "Before the first heading.",
            "# Default 5",
            mark("default"),
            "Text.",
            "```bash",
            "# a comment in code, not a heading",
            "```",
            "<!--",
            "# nor one in a comment",
            "-->",
            "### Deeper",
            "",
            mark("deeper"),
            "Underlined",
            "----------",
            mark("underlined"),
            "",
        ]
    )
    found, problems = passages.read("docs/a.md", page, SYSTEMS)
    assert problems == []
    assert [(one.name, one.line) for one in found] == [("top", 1), ("default", 7), ("deeper", 20), ("underlined", 27)]
    assert (found[0].system, found[0].needs, found[0].relies) == ("query", ("product",), ("rule:one-source",))
    assert "passage:" not in found[1].text
    assert "not a heading" in found[1].text
    # The name stands in the mark, so a new heading keeps it.
    renamed, _ = passages.read("docs/a.md", page.replace("Default 5", "Default 10"), SYSTEMS)
    assert [one.name for one in renamed] == [one.name for one in found]


@pytest.mark.parametrize(
    ("page", "told"),
    [
        ("# A\n\nText.\n", "docs/a.md:1: the passage has no mark"),
        (f"Text first.\n\n# A\n{mark('a')}\n", "docs/a.md:1: the passage has no mark"),
        (f"# A\n\nText.\n{mark('a')}\n", "does not stand directly under its heading"),
        (f"# A\n{mark('a')}\n{mark('b')}\n", "a second mark"),
        (f"# A\n{mark('a', 'system: delivery' + chr(10) + 'relies: nothing')}\n", "needs a reason"),
        (f"# A\n{mark('a', 'system: delivery')}\n", "neither a list of entries nor `nothing`"),
        (f"# A\n{mark('a', 'relies: [rule:x]')}\n", "`system` is absent"),
        (f"# A\n{mark('a', 'system: deliverry' + chr(10) + 'relies: [rule:x]')}\n", "there is no system `deliverry`"),
        (f"# A\n{mark('A name')}\n", "no name of small letters"),
        (f"# A\n{mark('a')}\n# B\n{mark('a')}\n", "has a passage `a` already"),
    ],
)
def test_a_wrong_or_absent_mark_is_named(page, told):
    _, problems = passages.read("docs/a.md", page, SYSTEMS)
    assert any(told in problem for problem in problems), problems


def test_a_relied_name_that_is_no_entry_and_a_run_with_no_passage_fail(tmp_path):
    assert passages.read_all(tmp_path) == ([], ["no passage was read"])
    body = "system: delivery\nrelies: [function:hydro_fetch.delivery.deliver.gone, file:absent.yml]"
    found, problems = passages.read("docs/a.md", f"# A\n{mark('a', body)}\n")
    assert problems == []
    told = uses.check(found)
    assert any("there is no entry `function:hydro_fetch.delivery.deliver.gone`" in line for line in told), told
    assert any("there is no file `absent.yml`" in line for line in told), told


def test_the_copy_the_site_is_built_from_shows_no_mark(tmp_path):
    docs, copy = tmp_path / "docs", tmp_path / "copy"
    docs.mkdir()
    shown = f"Write `<!-- passage: name -->` under a heading.\n\n```\n{mark('shown')}\n```\n<!-- a comment -->\n"
    (docs / "index.md").write_text(f"# A\n{mark('a')}\n{shown}", encoding="utf-8")
    choice = SimpleNamespace(texts={"index.md": (docs / "index.md").read_text(encoding="utf-8")})
    build.write_copy(docs, copy, choice)
    assert (copy / "index.md").read_text(encoding="utf-8") == "# A" + "\n" * (mark("a").count("\n") + 2) + shown
