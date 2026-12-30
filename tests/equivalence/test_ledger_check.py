"""Tests of the ledger check on copies of the small package."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from hydro_fetch.equivalence import ledger_check

from . import ledger_package
from .ledger_package import EXTRACTION_KEY, LEGACY_FILE, Package, append_restamp, git


@pytest.fixture
def package(tmp_path):
    return ledger_package.build(tmp_path / "base")


def _edit_row(text: str, pair_id: str, **changes: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    in_row = False
    seen: set[str] = set()
    for line in lines:
        if line.strip() == "[[row]]":
            in_row = False
        if line == f'pair_id = "{pair_id}"':
            in_row = True
        if in_row and " = " in line:
            key = line.split(" = ", 1)[0]
            if key in changes:
                line = f"{key} = {json.dumps(changes[key])}"
                seen.add(key)
        out.append(line)
    for key, value in changes.items():
        if key not in seen:
            for index, line in enumerate(out):
                if line == f'pair_id = "{pair_id}"':
                    out.insert(index + 1, f"{key} = {json.dumps(value)}")
                    break
    return "\n".join(out) + "\n"


def _findings(package: Package) -> str:
    result = ledger_check.check(package.root)
    assert isinstance(result, ledger_check.Findings), result
    return "\n".join(result.findings)


def test_a_clean_copy_passes_and_the_check_writes_nothing(package):
    result = ledger_check.check(package.root)
    assert isinstance(result, ledger_check.Clean), result
    assert result.figures == {"pairs": 3, "rows": 3, "unmeasured": 2}
    assert git(package.root, "status", "--porcelain").stdout == ""
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(package.script)],
        cwd=package.root,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "unmeasured rows: 2" in done.stdout
    assert git(package.root, "status", "--porcelain").stdout == ""


def test_an_empty_list_of_pairs_fails_by_name(package):
    package.pairs_path.write_text("[]\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(package.script)],
        cwd=package.root,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1
    assert "no pair" in (done.stdout + done.stderr).lower()
    message = _findings(package)
    assert "no pair" in message.lower()


def test_the_check_has_no_option_to_skip_it(package):
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(package.script), "--skip"],
        cwd=package.root,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2
    assert git(package.root, "status", "--porcelain").stdout == ""


def test_a_comment_a_format_or_a_decorator_changes_nothing(package):
    source = package.root / "src/smallpkg/methods.py"
    text = source.read_text(encoding="utf-8")
    text = "# a comment\n" + text
    text = text.replace("    return value * 2", "    return value*2")
    text = text.replace(
        '@replaces("smallpkg.methods:legacy_a", pair_id="pair-a")',
        '@replaces("smallpkg.methods:legacy_a", pair_id="pair-a")\n@staticmethod',
    )
    text = text.replace("def legacy_a(value):", "@staticmethod\ndef legacy_a(value):")
    source.write_text(text, encoding="utf-8")
    assert isinstance(ledger_check.check(package.root), ledger_check.Clean)


def test_a_changed_constant_on_the_current_side_stops_until_restamped(package):
    source = package.root / "src/smallpkg/methods.py"
    text = source.read_text(encoding="utf-8")
    source.write_text(text.replace("    return value * 2", "    return value * 3"), encoding="utf-8")
    message = _findings(package)
    for needle in (
        "pair-a",
        "smallpkg.methods:current_a",
        "smallpkg.methods:legacy_a",
        "recorded current digest",
        "computed current digest",
        "the current method multiplies by two",
        "the product wanted a scale, not an offset",
        "values are finite floats",
        "unmeasured",
        "return value * 3",
        "return value * 2",
        "revise the ledger row",
        "restamp",
        "smallpkg/methods.py",
    ):
        assert needle in message, needle
    assert "pair-b" not in message
    check = subprocess.run(
        [sys.executable, "-I", "-S", str(package.script)],
        cwd=package.root,
        capture_output=True,
        text=True,
    )
    assert check.returncode == 1
    assert "unmeasured rows: 2" in check.stdout
    digest = ledger_check.location_digest(package.root, "smallpkg.methods:current_a")[0]
    package.ledger_path.write_text(
        append_restamp(
            package.ledger_path.read_text(encoding="utf-8"),
            "pair-a",
            digest,
            "the change does not alter the departure",
        ),
        encoding="utf-8",
    )
    assert isinstance(ledger_check.check(package.root), ledger_check.Clean)
    source.write_text(text.replace("    return value * 2", "    return value * 4"), encoding="utf-8")
    assert isinstance(ledger_check.check(package.root), ledger_check.Findings)


def test_revising_the_row_clears_the_stop(package):
    source = package.root / "src/smallpkg/methods.py"
    source.write_text(
        source.read_text(encoding="utf-8").replace("    return value * 2", "    return value * 3"),
        encoding="utf-8",
    )
    digest = ledger_check.location_digest(package.root, "smallpkg.methods:current_a")[0]
    package.ledger_path.write_text(
        _edit_row(
            package.ledger_path.read_text(encoding="utf-8"),
            "pair-a",
            current_side_ast_digest=digest,
        ),
        encoding="utf-8",
    )
    assert isinstance(ledger_check.check(package.root), ledger_check.Clean)


def test_the_changed_code_falls_back_to_present_code_without_a_recorded_version(package):
    source = package.root / "src/smallpkg/methods.py"
    source.write_text(
        source.read_text(encoding="utf-8").replace("    return value * 2", "    return value * 3"),
        encoding="utf-8",
    )
    package.ledger_path.write_text(
        _edit_row(
            package.ledger_path.read_text(encoding="utf-8"),
            "pair-a",
            current_side_ast_digest="sha256:" + "0" * 64,
        ),
        encoding="utf-8",
    )
    message = _findings(package)
    assert "present code of" in message and "return value * 3" in message


def test_a_changed_legacy_side_stops_and_no_stamp_clears_it(package):
    source = package.root / "src/smallpkg/methods.py"
    source.write_text(
        source.read_text(encoding="utf-8").replace("    return value + 1", "    return value + 2"),
        encoding="utf-8",
    )
    message = _findings(package)
    assert "legacy side changed" in message
    assert "return value + 2" in message
    assert "legacy side must be restored" in message
    digest = ledger_check.location_digest(package.root, "smallpkg.methods:current_a")[0]
    package.ledger_path.write_text(
        append_restamp(package.ledger_path.read_text(encoding="utf-8"), "pair-a", digest, "tried to clear it"),
        encoding="utf-8",
    )
    assert isinstance(ledger_check.check(package.root), ledger_check.Findings)


def test_a_changed_stored_extraction_stops(package):
    extraction = ledger_check.extraction_file(package.root, EXTRACTION_KEY)
    extraction.write_text("def legacy_c(text):\n    return text.rstrip()\n", encoding="utf-8")
    message = _findings(package)
    assert "pair-c" in message and "legacy side changed" in message and "text.rstrip" in message


def test_an_absent_legacy_side_stops_without_retired_in(package):
    source = package.root / "src/smallpkg/methods.py"
    text = source.read_text(encoding="utf-8")
    start = text.index("def legacy_a")
    end = text.index('@replaces("smallpkg.methods:legacy_b"')
    source.write_text(text[:start] + text[end:], encoding="utf-8")
    message = _findings(package)
    assert "the legacy side is absent and retired_in is not set" in message


def test_retired_in_wants_the_side_absent_and_the_final_digest_equal(package):
    source = package.root / "src/smallpkg/methods.py"
    text = source.read_text(encoding="utf-8")
    start = text.index("def legacy_a")
    end = text.index('@replaces("smallpkg.methods:legacy_b"')
    source.write_text(text[:start] + text[end:], encoding="utf-8")
    ledger_path = package.ledger_path
    original = ledger_path.read_text(encoding="utf-8")
    recorded = package.ledger.rows_for("pair-a")[0].pre_refactor_ast_digest
    ledger_path.write_text(
        _edit_row(original, "pair-a", retired_in="2026-12-29", final_digest="sha256:" + "0" * 64),
        encoding="utf-8",
    )
    message = _findings(package)
    assert "does not equal the last recorded digest" in message
    ledger_path.write_text(
        _edit_row(original, "pair-a", retired_in="2026-12-29", final_digest=recorded),
        encoding="utf-8",
    )
    assert isinstance(ledger_check.check(package.root), ledger_check.Clean)
    source.write_text(text, encoding="utf-8")
    message = _findings(package)
    assert "legacy side is present although retired_in" in message


def test_a_snapshot_path_that_does_not_resolve_stops_with_its_commit(package):
    legacy = package.root / LEGACY_FILE
    legacy.unlink()
    git(package.root, "add", "-A")
    git(package.root, "commit", "-q", "-m", "remove the snapshot")
    sha = git(package.root, "rev-parse", "HEAD").stdout.strip()
    message = _findings(package)
    assert "snapshot_path" in message
    assert "removed or renamed in" in message
    assert sha in message


def test_a_pair_without_a_row_and_a_row_without_a_pair_stop(package):
    package.ledger_path.write_text(
        package.ledger_path.read_text(encoding="utf-8").replace('pair_id = "pair-b"', 'pair_id = "pair-z"'),
        encoding="utf-8",
    )
    message = _findings(package)
    assert "pair pair-b: the pair has no ledger row" in message
    assert "pair pair-z: the ledger has a row for no pair" in message


def test_the_row_is_read_from_the_ledger_file_and_an_unreadable_ledger_stops(package):
    package.ledger_path.write_text("[[row]\n", encoding="utf-8")
    message = _findings(package)
    assert "cannot parse the ledger" in message
    package.ledger_path.unlink()
    message = _findings(package)
    assert "cannot read the ledger" in message
