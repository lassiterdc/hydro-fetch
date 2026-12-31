"""Count the register rows against the items and refuse an unapproved verdict.

``python -m hydro_fetch.equivalence.register_checks [--only PATH]`` checks the legacy files whose path
is PATH or lies under it, and exits 1 on any finding.
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import tokenize
import warnings
from collections.abc import Iterable
from pathlib import Path

from hydro_fetch.equivalence import register
from hydro_fetch.equivalence.corpus_record import Check, Clean, Findings, Item, Result, items
from hydro_fetch.equivalence.range_cutter import RULE, CorpusError, cut_range, label
from hydro_fetch.markers import promotable

_MARKER = re.compile(r"^\s*# ?%%|^#!|^\s*#.*coding[:=]")


def _is_code(body: str) -> bool:
    for source in (body, f"{body} pass"):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                statements = ast.parse(source).body
        except (SyntaxError, ValueError):
            continue
        if not statements:
            return False
        node = statements[0]
        if isinstance(node, ast.AnnAssign):
            return node.value is not None
        if isinstance(node, ast.Expr):
            return any(isinstance(n, ast.Call | ast.Subscript) for n in ast.walk(node))
        return True
    return False


@promotable("equivalence")
def commented_code(lines: list[str]) -> set[int]:
    """Numbers of the comment lines that parse as Python code on their own."""
    whole = {n for n, line in enumerate(lines, 1) if line.lstrip().startswith("#")}
    try:
        source = io.StringIO("".join(f"{line}\n" for line in lines))
        comments = {t.start[0] for t in tokenize.generate_tokens(source.readline) if t.type == tokenize.COMMENT}
        whole &= comments  # a line inside a string is not a comment
    except (SyntaxError, tokenize.TokenError):
        pass
    return {
        number
        for number in whole
        if not _MARKER.match(lines[number - 1]) and _is_code(lines[number - 1].lstrip().lstrip("#").strip())
    }


def _commented_findings(item: Item, row: register.Row, lines: list[str], detected: set[int]) -> list[str]:
    findings = []
    listed: set[int] = set()
    for run in row.values.get("commented", []):
        first, last = run["lines"]
        span = set(range(first, last + 1))
        listed |= span
        inside = span and item.first <= first and last <= item.last
        comments = inside and all(lines[n - 1].lstrip().startswith("#") or not lines[n - 1].strip() for n in span)
        if not comments or (item.path.endswith(".py") and not span & detected):
            findings.append(f"{item.key}: commented lines {first}-{last} are listed and not found")
    for number in sorted(n for n in detected - listed if item.first <= n <= item.last):
        findings.append(f"{item.key}: line {number} is commented-out code missing from the row")
    return findings


def _row_findings(root: Path, row: register.Row, known_systems: set[str], verdicts: dict[str, str]) -> list[str]:
    item = row.item
    findings = []
    if row.get("digest") != label(RULE, cut_range(root, item.path, item.first, item.last)):
        findings.append("its digest differs from the cut")
    verdict = row.get("verdict")
    if verdict not in register.VERDICTS:
        findings.append(f"unknown verdict {verdict!r}")
    if not row.get("reason"):
        findings.append("empty reason")
    if verdict == "scope-in" and row.get("system") not in known_systems:
        findings.append(f"unknown system {row.get('system')!r}")
    if "same_as" in row.values:
        if verdict != "discard":
            findings.append("same_as is only for a discard row")
        same_as = row.values.get("same_as")
        same_as = same_as.strip() if isinstance(same_as, str) else ""
        if not same_as:
            findings.append("same_as is empty")
        elif same_as not in verdicts:
            findings.append(f"same_as names no register row: {same_as}")
        elif verdicts[same_as] != "scope-in":
            findings.append(f"same_as names a row that is not scope-in: {same_as}")
    gate = row.values.get("gate", {})
    approved = all(str(gate.get(name, "")).strip() for name in ("date", "quote"))
    if verdict == "scope-out":
        if not approved:
            findings.append("a scope-out with no approval")
        destination = row.values.get("destination", {})
        missing = [n for n in ("project", "record", "commit", "date") if not str(destination.get(n, "")).strip()]
        if not isinstance(destination.get("member"), bool) or missing:
            findings.append(f"a scope-out with an incomplete destination: {', '.join(missing or ['member'])}")
    if not approved and not row.get("obvious"):
        findings.append("neither an approval nor a fact that makes the verdict obvious")
    parts = row.values.get("parts", []) or []
    if parts and verdict != "scope-in":
        findings.append("parts are only for a scope-in row")
    for number, part in enumerate(parts):
        first, last = part["lines"]
        span = f"{first}-{last}"
        if first < item.first or last > item.last:
            findings.append(f"part lines {span} lies outside its item {item.first}-{item.last}")
        if part["system"] not in known_systems:
            findings.append(f"part lines {span} names unknown system {part['system']!r}")
        for other in parts[:number]:
            other_first, other_last = other["lines"]
            if first <= other_last and other_first <= last:
                findings.append(f"parts lines {span} and {other_first}-{other_last} overlap")
    return [f"{item.key}: {finding}" for finding in findings]


def _is_open(row: register.Row) -> bool:
    destination = row.values.get("destination", {})
    return (
        row.values.get("verdict") == "scope-out"
        and destination.get("member") is True
        and not str(destination.get("blocking", "")).strip()
    )


def _selected(path: str, only: str | None) -> bool:
    return only is None or path == only or path.startswith(only.rstrip("/") + "/")


def _all_verdicts(root: Path) -> dict[str, str]:
    """Item key to verdict for every readable register row, for checking ``same_as`` targets."""
    found: dict[str, str] = {}
    for legacy_path, file in register.register_files(root).items():
        try:
            rows = register.read_file(file, legacy_path)
        except CorpusError:
            continue
        for row in rows:
            found[row.item.key] = str(row.get("verdict") or "")
    return found


@promotable("equivalence")
def check(root: Path, only: str | None = None, enumeration: Iterable[Item] | None = None) -> Result:
    enumeration = list(items(root) if enumeration is None else enumeration)
    if not enumeration:
        return Findings(("the enumeration holds no item",))
    by_path: dict[str, list[Item]] = {}
    for item in enumeration:
        if _selected(item.path, only):
            by_path.setdefault(item.path, []).append(item)
    if only is not None and not by_path:
        return Findings((f"{only}: no legacy file",))
    files = register.register_files(root)
    known_systems = register.systems(root)
    verdicts = _all_verdicts(root)
    findings = [
        f"{path}: its register file names no item" for path in files if _selected(path, only) and path not in by_path
    ]
    open_rows = rows_read = 0
    for path, expected in by_path.items():
        if path not in files:
            findings.append(f"{path}: no register file")
            continue
        try:
            rows = register.read_file(files[path], path)
        except CorpusError as error:
            findings.append(str(error))
            continue
        data = (root / path).read_bytes()
        lines = data.decode("utf-8-sig", errors="replace").splitlines()
        detected = commented_code(lines) if path.endswith(".py") else set()
        counts = dict.fromkeys(expected, 0)
        for row in rows:
            rows_read += 1
            if row.item not in counts:
                findings.append(f"{row.item.key}: the row names no item")
                continue
            counts[row.item] += 1
            findings.extend(_row_findings(root, row, known_systems, verdicts))
            findings.extend(_commented_findings(row.item, row, lines, detected))
            open_rows += _is_open(row)
        findings.extend(
            f"{item.key}: {'no row' if count == 0 else f'{count} rows'}" for item, count in counts.items() if count != 1
        )
    if only is None:
        print(f"register: {open_rows} scope-out(s) OPEN at their receiver")
    if findings:
        return Findings(tuple(findings))
    return Clean({"rows": rows_read, "open": open_rows})


REGISTER_CHECK = Check("register", "corpus record", check)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the verdict register.")
    parser.add_argument("--only", help="a legacy file or directory")
    arguments = parser.parse_args(argv)
    result = check(Path.cwd(), arguments.only)
    if isinstance(result, Clean):
        print(f"clean: {result.figures['rows']} row(s), {result.figures['open']} OPEN")
        return 0
    print(*result.findings if isinstance(result, Findings) else [result], sep="\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
