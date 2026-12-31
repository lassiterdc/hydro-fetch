"""The patterns of the scan for private references: every one fires, ordinary text does not.

Each example that must be found is put together from parts, so that this file matches nothing itself.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("scan_private", ROOT / "scripts" / "scan_private.py")
sp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)

REF = "AD" + "R-14"  # a reference for the tests to plant
MUST_FIRE = [
    "see ADR" + "-14 for this",
    "the parent AD" + "R-n grammar",
    "under R" + "32 the rule holds",
    "as ruled at D1" + "32",
    "landed in chunk" + " 6a" + ".4",
    "the 7a" + ".1 change",
    "packa" + "ge 3a reviewer tests",
    "nothing in this work " + "chunk",
    "read library/" + "docs/p" + "lanning/x.md",
    "the agentic-" + "workspace record",
    "ask the snakemake-" + "specialist",
    "the P" + "IP says",
    "ruling U-" + "21 applies",
    "open" + " item O" + "-2",
    "the TO" + "-5 line",
    "the co" + "der's tests of the cutting function",
    "ask the coord" + "inator about it",
    "reported in the returning se" + "at's note",
    "measured in the build " + "return",
    "Build" + " class: NEW CAPABILITY",
    "done on developer" + " directive",
    "Ruled by th" + "e developer on 2026-08-17",
    "a develope" + "r ruling gives it",
    "not found by the absorbi" + "ng agent",
    "participant C as Claud" + "e Code",
    "generated from copier-pyth" + "on-template",
    "stored privately in claude-w" + "orkspace",
    "the suba" + "gent transcripts",
    "added by refact" + "or-plan audit",
    "follows a plan-then" + "-implement workflow",
    "participant P as Planni" + "ng Doc",
    "D->>C: /proceed-with" + "-implementation",
    "by decisi" + "on 3.3 and is",
    "as the cell that calls it does (row" + " 108)",
    "Invocation isolation (B4" + "-4, arm 2)",
    "the Definitio" + "n of Done line",
    "Coord" + "inator reads the returns",
    "Developer" + " directive: keep it",
    "Build " + "return shows it",
    "as the approve" + "d shape's unit table states",
    "measured in the review" + " return",
    "per the reviewe" + "r return",
    "set out in the builder" + " return",
    "done on the developer's" + " instruction",
    "a developer" + " directive applies",
    "the developer'" + "s rule for unseeded calls",
    "the devel" + "oper ruled that site unregistered",
    "not found by the implement" + "ing agent",
    "as the reviewi" + "ng agent reports",
    "asked of the buildin" + "g agent",
    "run /qaqc-a" + "nd-commit",
    "run /plan-imp" + "lementation",
    "run /plan-and" + "-implement",
    "this shape" + " stage ends",
    "each shape i" + "teration adds one",
    "an open" + " item remains",
    "Reviewi" + "ng agent reports it first",
    "at the developer" + "'s request",
    "The develo" + "per decided that it moves",
    "the developer's" + " preference for the code",
    "ruled as DR" + "-6 says",
]
MUST_NOT_FIRE = [
    "chi-square with P-1 degrees of freedom",
    "tolerance 1E-03 and 5e-04",
    "encoded as UTF-8",
    "a SHA-256 digest",
    "licensed AGPL-3.0-or-later",
    "an R2 of 0.9",
    "Python 3.12 and numpy 2.4",
    "the shape of the array",
    "the plan for the season",
    "/.claude/",
    "/CLAUDE.md",
    "/.codex/",
    "/AGENTS.md",
    "which a reviewer will ask about",
    "reproduced by the reviewer",
    'chunks = dict(year = "auto")',
    "the first chunk of the array",
    "the coordinates of the gauge",
    "an encoder and a decoder",
    "On a developer machine, link the folder",
    "the developer's environment cannot move a test",
    "Developers that use our General Public Licenses",
    "scoped-in rows 0, family tests 0",
    "rows 1, surviving 2",
    "a peak discharge Q100 and an F1 score of 0.9",
    "the ledger records a verdict per session",
    "Reviewer tests for the divergence detector",
]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit(root: Path, files: dict[str, str], message: str = "add files") -> str:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


def make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    return root


@pytest.fixture(autouse=True)
def own_git_and_no_private_list(monkeypatch):
    """No setting of this machine reaches a test repository or adds private patterns."""
    for name in [n for n in os.environ if n.startswith("GIT_")] + ["PRIVATE_PATTERNS", "HYDRO_FETCH_PROJECTS"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")


def places(root: Path, tmp_path: Path, *argv: str) -> tuple[int, set[str]]:
    """The exit status of a scan of `root` and the places it reports."""
    report = tmp_path / "report.json"
    report.unlink(missing_ok=True)
    status = sp.main([*argv, "--report", str(report)], root)
    found = json.loads(report.read_text()) if report.exists() else []
    return status, {finding["place"] for finding in found}


def test_each_reference_form_is_reported_and_ordinary_text_is_not(tmp_path):
    root = make_repo(tmp_path / "r")
    commit(root, {"a.py": "".join(f"x = 1  # {line}\n" for line in MUST_FIRE)})
    commit(root, {"b.py": "".join(f"x = 1  # {line}\n" for line in MUST_NOT_FIRE)})
    _, found = places(root, tmp_path)
    found = {place for place in found if ".py:" in place}
    assert [line for n, line in enumerate(MUST_FIRE, 1) if f"a.py:{n}" not in found] == []
    assert sorted(place for place in found if place.startswith("b.py")) == []


def test_a_file_name_is_reported_like_its_bytes(tmp_path):
    root = make_repo(tmp_path / "r")
    commit(root, {"tests/test_x_7" + "a_1_review.py": "x = 1\n"})
    assert places(root, tmp_path) == (1, {"file name in the working tree"})


def test_exit_codes(tmp_path):
    clean, dirty, empty = (make_repo(tmp_path / name) for name in "cde")
    commit(clean, {"a.py": "x = 1\n"})
    commit(dirty, {"a.py": f"# {REF}\n"})
    assert [sp.main([], root) for root in (clean, dirty, empty)] == [0, 1, 2]


def test_the_scan_and_its_examples_match_nothing_themselves(tmp_path):
    names = [".gitleaks.toml", "scripts/scan_private.py", ".githooks/pre-push"]
    names += ["tests/test_planning_references.py", "tests/test_scan_private.py"]
    root = make_repo(tmp_path / "r")
    commit(root, {name: (ROOT / name).read_text(encoding="utf-8") for name in names})
    assert places(root, tmp_path) == (0, set())
