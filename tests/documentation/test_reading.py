"""The record of a reading of all pages, and its check."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import reading  # noqa: E402

PAGES = "- {page: index.md, title: Home}\n- {page: guide.md, title: Guide}\n"
GUIDE = "# Guide\n<!-- passage: guide\nsystem: query\nrelies: nothing\nbecause: a test\n-->\n\nRead it.\n"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "pages.yaml").write_text(PAGES, encoding="utf-8")
    (tmp_path / "docs" / "guide.md").write_text(GUIDE, encoding="utf-8")
    (tmp_path / "README.md").write_text("# Small\n", encoding="utf-8")
    register = tmp_path / "tests" / "equivalence" / "register"
    register.mkdir(parents=True)
    (register / "systems.toml").write_text(
        '[[system]]\nname = "query"\ncomplete = true\n[[system]]\nname = "fitness"\nsentence = "Judging."\n',
        encoding="utf-8",
    )
    (tmp_path / "docs" / "index.md").write_text(
        "# Start\n<!-- passage: start\nsystem: query\nrelies: nothing\nbecause: a test\n-->\n\nThe [guide](guide.md).\n",
        encoding="utf-8",
    )
    return tmp_path


def digest(root: Path, tmp_path_factory) -> str:
    return reading.write_pages(root, tmp_path_factory.mktemp("pages"))


def record(root: Path, pages: str, *questions: dict) -> None:
    row = {"commit": "abc", "pages": pages, "by": "reader", "date": "2026-01-01", "questions": list(questions)}
    (root / "docs" / "readings.yaml").write_text(yaml.safe_dump([row]), encoding="utf-8")


def status(root: Path, tag: str | None = None) -> int:
    return reading.main(["check", *(["--tag", tag] if tag else [])], root)


def test_a_reading_holds_until_a_page_changes(root, tmp_path_factory):
    assert status(root) == 1
    record(root, digest(root, tmp_path_factory))
    assert status(root) == 0  # the record itself is no page
    (root / "docs" / "guide.md").write_text(GUIDE.replace("system: query", "system: product"), encoding="utf-8")
    assert status(root) == 0  # readers do not see the marks
    (root / "docs" / "guide.md").write_text(GUIDE.replace("Read it.", "Read all of it."), encoding="utf-8")
    assert status(root) == 1


@pytest.mark.parametrize("change", ["docs/pages.yaml", "README.md"])
def test_menus_and_the_readme_are_read(root, tmp_path_factory, change):
    record(root, digest(root, tmp_path_factory))
    path = root / change
    path.write_text(path.read_text(encoding="utf-8").replace("Guide}", "Manual}") + "\n", encoding="utf-8")
    assert status(root) == 1


def test_every_question_needs_an_answer(root, tmp_path_factory):
    pages = digest(root, tmp_path_factory)
    question = {"place": "guide.md", "question": "Which?"}
    record(root, pages, question)
    assert status(root) == 1
    record(root, pages, question | {"answer": " "})
    assert status(root) == 1
    record(root, pages, question | {"answer": "That one."})
    assert status(root) == 0


@pytest.mark.parametrize("tag", ["v0.2.0", "v0.2.0rc1"])
def test_a_missing_reading_stops_a_release_and_a_trial(root, tmp_path_factory, capsys, tag):
    record(root, digest(root, tmp_path_factory))  # of the development copy
    (root / "docs" / "guide.md").write_text(GUIDE + "More.\n", encoding="utf-8")
    assert status(root, tag) == 1
    assert "readings.yaml: no reading of these pages" in capsys.readouterr().out


def test_the_reading_of_a_version_is_of_the_chosen_pages(root, tmp_path):
    guide = root / "docs" / "guide.md"
    guide.write_text(
        GUIDE + "\n## Later\n<!-- passage: later\nsystem: fitness\nrelies: nothing\nbecause: x\n-->\n\nSoon.\n"
    )
    chosen = reading.write_pages(root, tmp_path / "chosen", version="0.2.0")
    assert "Soon." not in (tmp_path / "chosen" / "guide.md").read_text(encoding="utf-8")
    record(root, chosen)
    assert status(root, "v0.2.0") == 0
    assert status(root) == 1  # the development copy shows more
    guide.write_text(guide.read_text(encoding="utf-8").replace("Soon.", "Very soon."), encoding="utf-8")
    assert status(root, "v0.2.0") == 0  # what the version leaves out is not read


def test_a_record_without_its_form_fails_even_for_a_matching_digest(root, tmp_path_factory):
    pages = digest(root, tmp_path_factory)
    (root / "docs" / "readings.yaml").write_text(f"- {{pages: {pages}}}\n", encoding="utf-8")
    assert status(root) == 1


def test_pages_are_written_without_marks_and_only_into_an_empty_folder(root, tmp_path):
    assert reading.main(["pages", "--output", str(tmp_path / "out")], root) == 0
    assert "passage:" not in (tmp_path / "out" / "guide.md").read_text(encoding="utf-8")
    assert reading.main(["pages", "--output", str(tmp_path / "out")], root) == 1
