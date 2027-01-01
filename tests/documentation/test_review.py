"""The comparison of the written pages with what they rely on, and its commands."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import reference  # noqa: E402
import review  # noqa: E402

CORE = '''
from small.helpers import shared


def root(value, limit=5):
    """A root."""
    return shared(value)


def unrelated():
    return 0
'''
HELPERS = """
def shared(value):
    return deeper(value)


def deeper(value):
    return value
"""
THING = "function:small.core.root"
PAIR = ("docs/a.md", "a", THING)
WHO = {"change_by": "author", "by": "editor", "editor": "editor"}
SEEN = {**WHO, "looked_at": "the passage and the docstring", "led_to": "unchanged"}


def page(name: str = "a", thing: str = THING, text: str = "Call it, and it answers.") -> str:
    return f"# Default 5\n<!-- passage: {name}\nsystem: query\nrelies: [{thing}]\n-->\n\n{text}\n"


def small(root: Path, core: str = CORE, helpers: str = HELPERS) -> review.Review:
    """A repository of its own: two modules, one listed function and the pages under `root`."""
    package = root / "src" / "small"
    package.mkdir(parents=True, exist_ok=True)
    for name, text in (("__init__", ""), ("core", core), ("helpers", helpers)):
        (package / f"{name}.py").write_text(text, encoding="utf-8")
    nothing = SimpleNamespace(decisions={}, datasets={}, classes={}, formats={}, fields={})
    sources = reference.Sources(
        registry=nothing,
        profile=nothing,
        result_form=nothing,
        rules={},
        models={},
        functions=[{"name": "small.core.root"}],
        commands={},
        package="small",
        search_path=root / "src",
        root=root,
    )
    return review.Review(sources, {"query": False, "delivery": True})


def written(tmp_path: Path, text: str | None = None) -> review.Review:
    """The repository with one page, confirmed and agreed to."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text(text or page(), encoding="utf-8")
    one = small(tmp_path)
    one.confirm(PAIR, **SEEN)
    one.agree("docs/a.md", change_by="author", editor="editor")
    return one


def failures(tmp_path: Path, **changed: str) -> list[str]:
    return small(tmp_path, **changed).check()[0]


def test_a_confirmed_page_passes_and_layout_or_unrelated_code_asks_nothing(tmp_path):
    written(tmp_path)
    assert failures(tmp_path) == []
    core = CORE.replace("    return shared(value)", "    # why\n    return shared( value )")
    core = core.replace("return 0", "return 1")
    assert failures(tmp_path, core=core) == []


@pytest.mark.parametrize(
    ("changed", "part"),
    [
        ({"core": CORE.replace("return shared(value)", "return shared(value) or 1")}, "code small.core.root"),
        ({"core": CORE.replace("A root.", "Another root.")}, "text"),
        ({"core": CORE.replace("limit=5", "limit=10")}, "allowed"),
        ({"helpers": HELPERS.replace("return deeper(value)", "return deeper(value) + 1")}, "uses small.helpers.shared"),
    ],
)
def test_each_changed_part_is_named_with_passage_and_thing(tmp_path, changed, part):
    written(tmp_path)
    told = failures(tmp_path, **changed)
    assert any(line.startswith(f"docs/a.md#a relying on {THING}: changed:") and part in line for line in told), told


@pytest.mark.parametrize("part", ["default", "value_version"])
def test_a_changed_default_or_value_version_is_named(tmp_path, part):
    written(tmp_path)
    one = small(tmp_path)
    setattr(one.entries[THING], part, "2")
    assert [reason for _, reason in one.waiting()] == [f"changed: {part}"]


def test_a_changed_passage_fails_and_keeps_its_name_and_the_page_its_agreement(tmp_path):
    written(tmp_path)
    path = tmp_path / "docs" / "a.md"
    path.write_text(page().replace("Default 5", "Default 10"), encoding="utf-8")
    told = failures(tmp_path)
    assert f"docs/a.md#a relying on {THING}: changed: passage" in told, told
    assert "docs/a.md: the page changed after the editor agreed to it" in told, told


def test_a_change_further_down_is_decided_once_for_every_passage_above(tmp_path):
    two = page() + page("b").replace("Default 5", "Other")
    one = written(tmp_path, two)
    one.confirm(("docs/a.md", "b", THING), **SEEN)
    deeper = HELPERS.replace("return value", "raise ValueError(value)")
    told = failures(tmp_path, helpers=deeper)
    assert told == ["small.helpers.deeper: changed further down, to be decided; above it: docs/a.md#a, docs/a.md#b"]

    changed = small(tmp_path, helpers=deeper)
    with pytest.raises(review.RefusedError, match="evidence"):
        changed.decide(["small.helpers.deeper"], behaviour="same", evidence="", **WHO)
    changed.decide(["small.helpers.deeper"], behaviour="same", evidence="the tests", **WHO)
    assert failures(tmp_path, helpers=deeper) == []

    again = HELPERS.replace("return value", "return -value")
    changed = small(tmp_path, helpers=again)
    changed.decide(["small.helpers.deeper"], behaviour="different", evidence="", **WHO)
    assert len(failures(tmp_path, helpers=again)) == 2
    changed.confirm(PAIR, **{**SEEN, "led_to": "corrected"})
    changed.confirm(("docs/a.md", "b", THING), **SEEN)
    assert failures(tmp_path, helpers=again) == []
    assert changed.rows["decisions"][-1]["passages_above"] == 2
    assert changed.rows["decisions"][-1]["became_wrong"] == 1


def test_neither_a_confirmation_nor_an_agreement_replaces_the_other_and_twice_or_lost_rows_fail(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text(page(), encoding="utf-8")
    one = small(tmp_path)
    one.agree("docs/a.md", change_by="author", editor="editor")
    assert f"docs/a.md#a relying on {THING}: not confirmed" in failures(tmp_path)
    one.confirm(PAIR, **SEEN)
    one.rows["agreements"] = []
    one._save()
    assert "docs/a.md: the editor has not agreed to the page" in failures(tmp_path)

    one.rows["confirmations"] += one.rows["confirmations"]
    one.rows["confirmations"][0]["editor"] = "author"
    (tmp_path / "docs" / "reviews.yaml").write_text(review.yaml.safe_dump(one.rows), encoding="utf-8")
    told = failures(tmp_path)
    assert any("two rows" in line for line in told), told
    assert any("the editor made the change" in line for line in told), told
    (tmp_path / "docs" / "a.md").write_text(page("renamed"), encoding="utf-8")
    assert any("there is no passage and thing docs/a.md#a " in line for line in failures(tmp_path))


def test_an_option_nobody_names_and_a_statement_of_a_finished_system_fail(tmp_path):
    written(tmp_path)
    (tmp_path / "docs" / "statements.yaml").write_text(
        "- {system: delivery, statement: the finished one}\n- {system: query, statement: the open one}\n",
        encoding="utf-8",
    )
    one = small(tmp_path)
    one.entries["option:x.y"] = reference.Entry("option:x.y", "An option.", "supported")
    problems, reports = one.check()
    assert "option:x.y: no passage names it" in problems
    assert "statements.yaml: delivery: the finished one: no passage says it" in problems
    assert reports == ["statements.yaml: query: the open one: no passage says it"]


@pytest.mark.parametrize(("editor", "on_github"), [("author", False), ("editor", True)])
def test_no_command_writes_for_its_author_or_on_github(tmp_path, monkeypatch, editor, on_github):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text(page(), encoding="utf-8")
    one = small(tmp_path)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    if on_github:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(review.RefusedError):
        one.agree("docs/a.md", change_by="author", editor=editor)
    assert not (tmp_path / "docs" / "reviews.yaml").exists()


def test_the_report_counts_what_the_last_changes_asked_for(tmp_path):
    def git(*args: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false")
        subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True)

    one = written(tmp_path)
    git("init")
    git("add", "docs")
    git("commit", "-m", "first")
    one.confirm(PAIR, **{**SEEN, "led_to": "corrected"})
    told = review.report(tmp_path, 5)
    assert "confirmations asked for: 2" in told
    assert "led to a corrected passage: 1" in told


def test_a_datum_check_asks_anew_when_what_it_hands_to_changes_and_not_for_layout(tmp_path):
    thing = "project-file:products.*.datum"
    pair = ("docs/a.md", "a", thing)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text(page(thing=thing), encoding="utf-8")
    shutil.copytree(ROOT / "src" / "hydro_fetch", tmp_path / "src" / "hydro_fetch")
    entries_file = tmp_path / "src" / "hydro_fetch" / "query" / "entries.py"
    text = entries_file.read_text(encoding="utf-8")
    start = text.index("def check_datum(")
    body = text.index("\n", text.index('"""', text.index('"""', start) + 3)) + 1

    def over_copy() -> review.Review:
        sources = reference.Sources(commands={}, search_path=tmp_path / "src", root=tmp_path)
        return review.Review(sources, {"query": False})

    over_copy().confirm(pair, **SEEN)
    entries_file.write_text(text[:body] + "    # why\n\n" + text[body:], encoding="utf-8")
    assert list(over_copy().waiting()) == []
    entries_file.write_text(text[:body] + "    if not value:\n        return value\n" + text[body:], encoding="utf-8")
    assert list(over_copy().waiting()) == [(pair, "changed: uses hydro_fetch.query.entries.check_datum")]
