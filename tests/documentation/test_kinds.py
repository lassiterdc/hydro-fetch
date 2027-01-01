"""The list of kinds, on a small repository and finished folder of its own, with the real `kinds.yaml`."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import kinds  # noqa: E402

TRACKED = (
    "docs/index.md",
    "docs/usage.md",
    "README.md",
    "HISTORY.md",
    "CONTRIBUTING.md",
    "CITATION.cff",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "openwiki/quickstart.md",
    "_old_code_to_refactor/README.md",
    "tests/README.md",
)
SITE = (
    "index.html",
    "usage/index.html",
    "reference/index.html",
    "search/index.html",
    "_static/basic.css",
    "_sources/usage.md.txt",
    "searchindex.js",
)


def put(root: Path, name: str, text: str = "Words.\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def track(root: Path, name: str) -> None:
    put(root, name)
    subprocess.run(["git", "add", name], cwd=root, check=True)


def finished(root: Path, pages: dict[str, list[str]]) -> None:
    contents = {"pages": [{"page": page, "headings": [], "entries": ids} for page, ids in pages.items()]}
    put(root, "build/docs/contents.json", json.dumps(contents))


@pytest.fixture
def project(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name in TRACKED:
        track(tmp_path, name)
    put(tmp_path, "pyproject.toml", '[project]\nname = "x"\ndescription = "What it is."\n')
    for name in SITE:
        put(tmp_path, f"build/docs/site/{name}")
    finished(tmp_path, {"": [], "usage/": [], "reference/": ["an-entry"]})
    return tmp_path


def test_every_candidate_has_its_place_and_the_result_says_what_was_read(project):
    result = kinds.survey(project)
    assert result.problems == []
    report = result.report()
    assert "guide page: 2" in report
    assert "package description and citation: 2" in report
    assert "openwiki/: 1 (generated notes" in report
    assert "made page: 1" in report


@pytest.mark.parametrize("name", ["notes.md", "src/pkg/NOTES.rst"])
def test_a_new_text_of_no_kind_is_refused(project, name):
    track(project, name)
    assert kinds.survey(project).problems == [f"{name}: a text of no kind and not left out (file)"]


@pytest.mark.parametrize("name", ["glossary/index.html", "_static/extra.html", "data.json"])
def test_a_new_sort_of_file_in_the_finished_folder_is_refused(project, name):
    put(project, f"build/docs/site/{name}")
    assert kinds.survey(project).problems == [f"{name}: a text of no kind and not left out (site)"]


@pytest.mark.parametrize(("name", "row"), [("HISTORY.md", "list of changes"), ("LICENSE", "LICENSE")])
def test_a_row_that_finds_nothing_is_refused(project, name, row):
    subprocess.run(["git", "rm", "-qf", name], cwd=project, check=True)
    assert kinds.survey(project).problems == [f"{row}: finds nothing, and no `may_be_empty` says why"]


def test_an_entry_goes_to_its_kind_and_a_new_sort_of_entry_is_refused(project):
    entries = {"option:units.linear": "A unit.", "function:x.deliver": "Deliver.", "script:scripts/x.py": ""}
    result = kinds.survey(project, entries=entries)
    assert result.problems == []
    assert [text.read() for text in kinds.texts("present", project, entries=entries)] == ["A unit."]
    assert [text.name for text in kinds.texts("griffe", project, entries=entries)] == ["function:x.deliver"]
    assert kinds.survey(project, entries={**entries, "table:x": "New."}).problems == [
        "table:x: a text of no kind and not left out (entry)"
    ]


def test_a_command_without_a_text_is_handed_to_the_check_of_presence(project):
    put(project, "pyproject.toml", '[project]\nname = "x"\ndescription = "d"\n[project.scripts]\nx = "x:main"\n')
    assert [(text.name, text.read()) for text in kinds.texts("present", project, entries={})] == [("command:x", "")]


def test_a_check_gets_the_files_and_pages_of_its_kinds(project):
    finished(project, {"": [], "usage/": ["an-entry"]})
    texts = kinds.texts("vale", project)
    got = {(text.kind, text.name) for text in texts}
    assert ("made page", "usage/index.html") in got
    assert ("menus and notices of ours", "index.html") in got
    assert ("page the site program adds", "search/index.html") in got
    assert ("package description and citation", "pyproject.toml: description") in got
    assert not any(name.startswith(("openwiki", "tests", "_static")) for _, name in got)
    assert all(text.read() for text in texts)
    with pytest.raises(kinds.KindsError, match="no kind is checked by `spelling`"):
        kinds.texts("spelling", project)


def test_a_left_out_part_without_a_reason_is_refused(project, tmp_path_factory):
    table = tmp_path_factory.mktemp("list") / "kinds.yaml"
    table.write_text(kinds.TABLE.read_text(encoding="utf-8") + "  - name: more\n    found: {files: [x]}\n")
    with pytest.raises(kinds.KindsError, match="`more` has no `reason`"):
        kinds.survey(project, table)
