"""Divide the legacy files into items, record them in a manifest, and run the checks over the records.

``python -m hydro_fetch.equivalence.corpus_record`` rewrites ``tests/equivalence/manifest.json``.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence.range_cutter import CorpusError, check_line_count, tracked_files
from hydro_fetch.markers import promotable

LEGACY = "_old_code_to_refactor"
RECORDS = "tests/equivalence"
MANIFEST = f"{RECORDS}/manifest.json"
RULE_NAME = "cells-and-definitions"
RULE_VERSION = 1

_MARKER = re.compile(r"^# ?%%")
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@dataclass(frozen=True)
class Item:
    """One unbroken line range of a legacy file."""

    path: str
    first: int
    last: int

    @property
    def key(self) -> str:
        return f"{self.path}:{self.first}-{self.last}"


def parse_key(key: str) -> Item:
    path, _, span = key.rpartition(":")
    first, _, last = span.partition("-")
    if not path or not first.isdigit() or not last.isdigit():
        raise CorpusError(f"{key!r} is not an item key")
    return Item(path, int(first), int(last))


@promotable("equivalence")
def python_ranges(source: str) -> list[tuple[int, int]] | None:
    """The item ranges of a Python source, or None when it does not parse.

    A new piece starts at a cell marker outside every statement, and before and after each top-level
    function or class. A comment directly above a definition goes with it. A piece with no code joins
    the piece before it, or the first piece when it is at the top.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    lines = source.splitlines()
    total = len(lines)
    if not total:
        return []
    spans = []
    for node in tree.body:
        start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
        spans.append((start, node.end_lineno or node.lineno, isinstance(node, _DEFINITIONS)))
    covered = {n for start, end, _ in spans for n in range(start, end + 1)}
    cuts = {1}
    cuts.update(n for n, line in enumerate(lines, 1) if _MARKER.match(line) and n not in covered)
    for start, end, is_definition in spans:
        if not is_definition:
            continue
        while start > 1 and start - 1 not in covered and lines[start - 2].startswith("#"):
            start -= 1
            if _MARKER.match(lines[start - 1]):
                break
        cuts.add(start)
        if end < total:
            cuts.add(end + 1)
    bounds = sorted(cuts)
    pieces = [(a, b - 1) for a, b in zip(bounds, [*bounds[1:], total + 1], strict=True)]
    merged: list[tuple[int, int]] = []
    pending = None
    for first, last in pieces:
        if any(first <= start <= last for start, _, _ in spans):
            merged.append((pending or first, last))
            pending = None
        elif merged:
            merged[-1] = (merged[-1][0], last)
        else:
            pending = pending or first
    return merged or [(1, total)]


def _describe(path: str, data: bytes) -> dict[str, Any]:
    check_line_count(path, data)
    lines = len(data.splitlines())
    ranges = None
    parses = True
    try:
        text = None if b"\0" in data else data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None:
        kind = "binary"
        lines = max(lines, 1)
    elif path.endswith(".py"):
        kind = "python"
        ranges = python_ranges(text.removeprefix("\ufeff"))
        parses = ranges is not None
    else:
        kind = "text"
    if ranges is None:
        ranges = [(1, lines)] if lines else []
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "lines": lines,
        "kind": kind,
        "parses": parses,
        "items": [list(r) for r in ranges],
    }


def build_manifest(root: Path) -> dict[str, Any]:
    paths = tracked_files(root, LEGACY)
    if not paths:
        raise CorpusError(f"no tracked file matches {LEGACY!r} in {root}")
    files = {path: _describe(path, (root / path).read_bytes()) for path in paths}
    whole = "".join(f"{path}\0{info['sha256']}\n" for path, info in files.items())
    return {
        "rule": {"name": RULE_NAME, "version": RULE_VERSION},
        "pattern": LEGACY,
        "set_digest": hashlib.sha256(whole.encode()).hexdigest(),
        "unparseable": sum(not info["parses"] for info in files.values()),
        "files": files,
    }


def items(root: Path) -> list[Item]:
    """Every item of every tracked legacy file."""
    return [
        Item(path, first, last) for path, info in build_manifest(root)["files"].items() for first, last in info["items"]
    ]


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_manifest(root: Path) -> dict[str, Any]:
    try:
        return json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CorpusError(f"{MANIFEST}: {error}") from error


def write_manifest(root: Path) -> None:
    write_json(root / MANIFEST, build_manifest(root))


@dataclass(frozen=True)
class Clean:
    figures: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Findings:
    findings: tuple[str, ...]


@dataclass(frozen=True)
class Void:
    cause: str


@dataclass(frozen=True)
class NotMeasured:
    absent: str


Result = Clean | Findings | Void | NotMeasured


@dataclass(frozen=True)
class Check:
    name: str
    depends_on: str | None
    run: Callable[[Path], Result]
    may_be_unmeasured: bool = False


@promotable("equivalence")
def run_checks(root: Path, checks: Sequence[Check]) -> dict[str, Result]:
    """One result per check. A check is Void when the check it depends on is not Clean."""
    results: dict[str, Result] = {}
    for check in checks:
        if check.depends_on and not isinstance(results[check.depends_on], Clean):
            results[check.name] = Void(f"the check it depends on, {check.depends_on}, is not clean")
            continue
        try:
            results[check.name] = check.run(root)
        except CorpusError as error:
            results[check.name] = Findings((str(error),))
    return results


def check_manifest(root: Path) -> Result:
    """Name each legacy file that differs from the committed manifest."""
    recorded = read_manifest(root)
    now = build_manifest(root)
    findings = []
    if recorded.get("rule") != now["rule"]:
        findings.append(f"the manifest was built by rule {recorded.get('rule')}, the rule is now {now['rule']}")
    old = recorded.get("files", {})
    for path in sorted(old.keys() | now["files"].keys()):
        if path not in old:
            findings.append(f"{path}: not in the manifest")
        elif path not in now["files"]:
            findings.append(f"{path}: in the manifest and not tracked")
        elif old[path] != now["files"][path]:
            findings.append(f"{path}: differs from the manifest")
    if not findings and recorded != now:
        findings.append("the manifest header differs from the legacy files")
    if findings:
        return Findings(tuple(findings))
    return Clean({"files": len(now["files"]), "unparseable": now["unparseable"]})


CORPUS_CHECK = Check("corpus record", None, check_manifest)


if __name__ == "__main__":
    write_manifest(Path.cwd())
