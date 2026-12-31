#!/usr/bin/env python3
"""List the outcome of every test in a pytest JUnit report, and a digest of the list.

Every test prints one line ``{outcome} {file}::{name}``, with the outcome ``passed``,
``failed``, ``error``, ``skipped``, ``xfailed`` or ``xpassed``. A skipped test carries its
reason behind it as `` - {reason}``. The last line gives the number of tests and a digest of
the sorted lines, so two machines can compare their outcomes. A report that is missing or
holds no test ends with status 1.

With ``--facts`` the four facts of the environment are printed before the last line. With
``--github`` the facts, the number and the digest are printed as one notice line.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree


def _file_of(classname: str) -> str:
    """The test file named by a report's class name."""
    return classname.replace(".", "/") + ".py"


def _outcome(case: ElementTree.Element) -> tuple[str, str | None]:
    """The outcome of one test case and, for a skip, its reason."""
    if case.find("error") is not None:
        return "error", None
    failure = case.find("failure")
    if failure is not None:
        message = failure.get("message") or ""
        if message.startswith("[XPASS(strict)]"):
            return "xpassed", None
        return "failed", None
    skipped = case.find("skipped")
    if skipped is not None:
        message = skipped.get("message") or skipped.text or ""
        if skipped.get("type") == "pytest.xfail":
            return "xfailed", None
        if "xfail-marked test passes unexpectedly" in message:
            return "xpassed", None
        return "skipped", message.removeprefix("Skipped: ")
    return "passed", None


def read_lines(path: Path) -> list[str]:
    """The sorted outcome lines of a JUnit report; refuse a missing, unreadable or empty report."""
    try:
        tree = ElementTree.parse(path)
    except OSError as error:
        raise ValueError(f"{path}: cannot be read: {error}") from error
    except ElementTree.ParseError as error:
        raise ValueError(f"{path}: not a readable XML report: {error}") from error
    lines: list[str] = []
    for case in tree.getroot().iter("testcase"):
        outcome, reason = _outcome(case)
        line = f"{outcome} {_file_of(case.get('classname') or '')}::{case.get('name') or ''}"
        if outcome == "skipped" and reason:
            line += f" - {reason}"
        lines.append(line)
    if not lines:
        raise ValueError(f"{path}: holds no test")
    return sorted(lines)


def digest_of(lines: Sequence[str]) -> str:
    """The digest of an outcome list."""
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def facts_text() -> str:
    """The four facts that identify the environment this process runs in."""
    from hydro_fetch.equivalence import environment

    return " ".join(f"{key}={value}" for key, value in environment.identity().as_dict().items())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="list_test_outcomes.py",
        description="List the outcome of every test in a JUnit report and the digest of the list.",
    )
    parser.add_argument("report", type=Path, help="the JUnit XML report")
    parser.add_argument("--facts", action="store_true", help="print the four facts of the environment")
    parser.add_argument("--github", action="store_true", help="print the facts, number and digest as one notice")
    parsed = parser.parse_args(argv)
    try:
        lines = read_lines(parsed.report)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    facts = facts_text() if parsed.facts or parsed.github else ""
    for line in lines:
        print(line)
    summary = f"{len(lines)} tests digest {digest_of(lines)}"
    if parsed.github:
        print(f"::notice::facts {facts} | {summary}")
    else:
        if parsed.facts:
            print(f"facts: {facts}")
        print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
