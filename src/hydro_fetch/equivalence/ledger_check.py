#!/usr/bin/env python3
"""Check that the divergence ledger still matches the code it records.

This module is started by its path, so it imports nothing of the package and uses the standard
library only. The check never writes the ledger or any other file, and it has no option that
skips it.

The pair list is ``src/hydro_fetch/equivalence/method_pairs.json`` and the ledger is
``src/hydro_fetch/equivalence/divergence_ledger.toml``; both are read relative to the repository
root that holds this file. The source scan that generates the pair list lives here too, because a
caller that may not import the package cannot be the only place it exists.

The digest of a ``module:function`` location covers that function's own node (and whatever is
nested in it), never the whole module: ``ast.parse``, every decorator cleared, ``ast.unparse``,
SHA-256. A stored extraction under ``tests/equivalence/extractions`` is parsed and unparsed as a
whole text in the same way when its legacy path ends in ``.py`` and it parses; any other stored
extraction is digested as its raw bytes.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PAIRS_PATH = Path("src/hydro_fetch/equivalence/method_pairs.json")
LEDGER_PATH = Path("src/hydro_fetch/equivalence/divergence_ledger.toml")
EXTRACTIONS = Path("tests/equivalence/extractions")
DIGEST_PREFIX = "sha256:"
_EXTRACTION = re.compile(r"^(?P<path>.+):(?P<first>\d+)-(?P<last>\d+)$")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_DEFINITION = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class CheckError(ValueError):
    """A source file or the list of pairs cannot be read into a pair."""


@dataclass(frozen=True)
class Clean:
    figures: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Findings:
    findings: tuple[str, ...]
    unmeasured: int = 0


Result = Clean | Findings


def root_of(script: str | Path | None = None) -> Path:
    """Return the repository root that holds the script at `script` (this file by default)."""
    return Path(script or __file__).resolve().parents[3]


# The source scan.


def _module_name(src: Path, path: Path) -> str:
    parts = list(path.relative_to(src).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _functions(node: ast.AST, prefix: str = ""):
    for child in getattr(node, "body", []):
        if not isinstance(child, _DEFINITION):
            continue
        name = f"{prefix}{child.name}"
        if isinstance(child, ast.ClassDef):
            yield from _functions(child, name + ".")
        else:
            yield name, child
            yield from _functions(child, name + ".")


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _string_literal(node: ast.AST | None, label: str, where: str) -> str:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or not node.value:
        raise CheckError(f"{where}: replaces() needs a non-empty string for {label}")
    return node.value


def _decorator(call: ast.Call, where: str) -> tuple[str, str]:
    if len(call.args) > 1:
        raise CheckError(f"{where}: replaces() takes one legacy side")
    unknown = sorted({kw.arg for kw in call.keywords if kw.arg not in ("legacy", "pair_id")})
    if unknown:
        raise CheckError(f"{where}: replaces() has unknown keyword(s) {', '.join(map(str, unknown))}")
    if call.args:
        legacy_node: ast.AST | None = call.args[0]
    else:
        legacy_node = next((kw.value for kw in call.keywords if kw.arg == "legacy"), None)
    legacy = _string_literal(legacy_node, "legacy", where)
    pair_node = next((kw.value for kw in call.keywords if kw.arg == "pair_id"), None)
    if pair_node is None:
        raise CheckError(f"{where}: replaces() needs pair_id=...")
    pair_id = _string_literal(pair_node, "pair_id", where)
    return legacy, pair_id


def scan_pairs(root: str | Path | None = None) -> list[dict[str, str]]:
    """Return the pairs declared by `@replaces` decorators under `root/src`, sorted by pair id.

    This reads the source with `ast` and imports nothing. A missing `src` directory has no pair.
    """
    src = Path(root or root_of()) / "src"
    if not src.is_dir():
        return []
    found: dict[str, dict[str, str]] = {}
    for path in sorted(src.rglob("*.py")):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            raise CheckError(f"{path}: cannot read as Python: {exc}") from exc
        module = _module_name(src, path)
        for qualname, function in _functions(tree):
            for decorator in function.decorator_list:
                name = _call_name(decorator.func if isinstance(decorator, ast.Call) else decorator)
                if name != "replaces":
                    continue
                where = f"{path}:{decorator.lineno}"
                if not isinstance(decorator, ast.Call):
                    raise CheckError(f"{where}: replaces needs its legacy side and pair_id")
                legacy, pair_id = _decorator(decorator, where)
                if pair_id in found:
                    raise CheckError(f"{where}: pair_id {pair_id!r} is declared twice")
                found[pair_id] = {
                    "pair_id": pair_id,
                    "current": f"{module}:{qualname}",
                    "legacy": legacy,
                }
    return [found[key] for key in sorted(found)]


# Digests.


def _clear_decorators(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if hasattr(node, "decorator_list"):
            node.decorator_list = []


def _prefixed(digest: hashlib._Hash) -> str:
    return DIGEST_PREFIX + digest.hexdigest()


def python_digest(source: str) -> str:
    """Return the digest of Python source with its decorators cleared and unparsed."""
    tree = ast.parse(source)
    _clear_decorators(tree)
    return DIGEST_PREFIX + hashlib.sha256(ast.unparse(tree).encode("utf-8")).hexdigest()


def function_node(source: str, name: str) -> ast.AST | None:
    """Return the function named `name` (a qualified name inside the module), or None.

    When the module defines the name more than once, the last definition is the one Python binds,
    so it is the one returned.
    """
    tree = ast.parse(source)
    found = None
    for qualname, node in _functions(tree):
        if qualname == name:
            found = node
    return found


def function_digest(source: str, name: str) -> str | None:
    """Return the digest of one function, or None when the source holds no such function."""
    node = function_node(source, name)
    if node is None:
        return None
    _clear_decorators(node)
    return DIGEST_PREFIX + hashlib.sha256(ast.unparse(node).encode("utf-8")).hexdigest()


def function_text(source: str, name: str) -> str | None:
    """Return the unparsed text of one function with its decorators cleared, or None."""
    node = function_node(source, name)
    if node is None:
        return None
    _clear_decorators(node)
    return ast.unparse(node)


def is_extraction_key(location: str) -> bool:
    """True when `location` is the key of a stored extraction such as `path:1-10`."""
    return _EXTRACTION.match(location) is not None


def extraction_file(root: Path, location: str) -> Path:
    match = _EXTRACTION.match(location)
    if match is None:
        raise CheckError(f"{location!r} is not an extraction key")
    return root / EXTRACTIONS / match["path"] / f"{match['first']}-{match['last']}.txt"


def _extraction_is_python(location: str) -> bool:
    match = _EXTRACTION.match(location)
    return match is not None and match["path"].endswith(".py")


def extraction_digest(root: Path, location: str) -> str | None:
    """Return the digest of a stored extraction, or None when its text is absent."""
    path = extraction_file(root, location)
    if not path.is_file():
        return None
    data = path.read_bytes()
    if _extraction_is_python(location):
        try:
            return python_digest(data.decode("utf-8"))
        except (UnicodeDecodeError, SyntaxError, ValueError):
            pass
    return _prefixed(hashlib.sha256(data))


def module_file(root: Path, module: str) -> Path:
    """Return the file of `module` under `src` or `root`, or its intended path when absent."""
    relative = Path(*module.split("."))
    for base in (root / "src", root):
        for candidate in (base / f"{relative}.py", base / relative / "__init__.py"):
            if candidate.is_file():
                return candidate
    return root / "src" / f"{relative}.py"


def _relative(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def location_digest(root: Path, location: str) -> tuple[str | None, str, int | None]:
    """Return the digest of a side's location, where it is, and the function line when known."""
    if is_extraction_key(location):
        path = extraction_file(root, location)
        return extraction_digest(root, location), _relative(root, path), None
    module, _, function = location.partition(":")
    path = module_file(root, module)
    if not path.is_file():
        return None, _relative(root, path), None
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, _relative(root, path), None
    try:
        node = function_node(source, function)
        digest = function_digest(source, function)
    except SyntaxError:
        return None, _relative(root, path), None
    line = None if node is None else node.lineno
    place = f"{_relative(root, path)}:{line}" if line is not None else _relative(root, path)
    return digest, place, line


# Git history, read only.


def _git_bytes(root: Path, *args: str) -> bytes | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def _history_shas(root: Path, relative: str) -> list[str]:
    output = _git_bytes(root, "log", "--format=%H", "--", relative)
    if output is None:
        return []
    return [line.strip() for line in output.decode("utf-8", "replace").splitlines() if line.strip()]


def _history_texts(root: Path, relative: str) -> list[str]:
    texts = []
    for sha in _history_shas(root, relative):
        blob = _git_bytes(root, "show", f"{sha}:{relative}")
        if blob is not None:
            texts.append(blob.decode("utf-8", "replace"))
    return texts


def _removal_commit(root: Path, relative: str) -> str | None:
    output = _git_bytes(root, "log", "-1", "--format=%H", "--", relative)
    if output is None:
        return None
    sha = output.decode("utf-8", "replace").strip()
    return sha or None


def _unified(old: str, new: str, label: str) -> str:
    lines = list(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=f"{label} (recorded digest)",
            tofile=f"{label} (working tree)",
            lineterm="",
        )
    )
    return "\n".join(lines) if lines else "(no text difference)"


def _present(code: str | None, label: str) -> str:
    if code is None:
        return f"(the present code of {label} is not found)"
    return f"present code of {label}:\n{code}"


def changed_code(root: Path, location: str, recorded: str) -> str:
    """Return the changed code: a diff against the recorded version, or the present code."""
    if is_extraction_key(location):
        path = extraction_file(root, location)
        present = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
        relative = _relative(root, path)
        python = _extraction_is_python(location)
        if present is not None:
            for sha in _history_shas(root, relative):
                blob = _git_bytes(root, "show", f"{sha}:{relative}")
                if blob is None:
                    continue
                text = blob.decode("utf-8", "replace")
                if python:
                    try:
                        digest = python_digest(text)
                    except (SyntaxError, ValueError):
                        digest = None
                else:
                    digest = _prefixed(hashlib.sha256(blob))
                if digest == recorded:
                    return _unified(text, present, relative)
        return _present(present, relative)
    module, _, function = location.partition(":")
    path = module_file(root, module)
    relative = _relative(root, path)
    present_source = path.read_text(encoding="utf-8") if path.is_file() else None
    present = None if present_source is None else function_text(present_source, function)
    for older in _history_texts(root, relative):
        try:
            digest = function_digest(older, function)
        except (SyntaxError, ValueError):
            continue
        if digest == recorded:
            old = function_text(older, function)
            if old is not None and present is not None:
                return _unified(old, present, f"{relative}:{function}")
            break
    return _present(present, f"{relative}:{function}")


# Reading the ledger without importing the package.

_ROOT_FIELDS = (
    "pair_id",
    "pre_refactor_location",
    "current_side_location",
    "current_side_ast_digest",
    "pre_refactor_ast_digest",
    "departure",
    "reason",
    "assumption_set",
    "measured_consequence",
    "date",
    "snapshot_path",
    "superseded_by",
    "retired_in",
    "final_digest",
    "restamps",
    "licence",
)


def _row_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    current: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "[[row]]":
            if current is not None:
                blocks.append("\n".join(current).strip("\n"))
            current = [line]
        elif current is not None:
            current.append(line)
    if current is not None:
        blocks.append("\n".join(current).strip("\n"))
    return blocks


def _render_row(row: dict[str, Any]) -> str:
    lines = ["[[row]]"]
    for name in _ROOT_FIELDS:
        if name in row:
            lines.append(f"{name} = {json.dumps(row[name], ensure_ascii=False)}")
    return "\n".join(lines)


# The checks.


def _row_findings(root: Path, row: dict[str, Any], raw: str) -> list[str]:
    pair_id = str(row.get("pair_id", "?"))
    current_location = str(row.get("current_side_location", ""))
    legacy_location = str(row.get("pre_refactor_location", ""))
    recorded_current = row.get("current_side_ast_digest", "")
    recorded_legacy = row.get("pre_refactor_ast_digest", "")
    restamps = row.get("restamps", [])
    problems: list[str] = []
    changed: list[tuple[str, str, str]] = []

    if isinstance(restamps, list) and restamps:
        last = restamps[-1]
        if (
            not isinstance(last, dict)
            or not isinstance(last.get("digest"), str)
            or not isinstance(last.get("reason"), str)
            or not last["reason"].strip()
        ):
            problems.append("the newest restamp needs a digest and a non-empty reason")
        else:
            recorded_current = last["digest"]

    current_digest, current_place, _ = location_digest(root, current_location)
    if current_digest is None:
        problems.append(f"the current side {current_location} does not resolve")
    elif current_digest != recorded_current:
        problems.append("the current side changed")
        changed.append(
            (current_location, str(recorded_current), changed_code(root, current_location, str(recorded_current)))
        )

    legacy_digest, legacy_place, _ = location_digest(root, legacy_location)
    legacy_present = legacy_digest is not None
    retired_in = row.get("retired_in")
    final_digest = row.get("final_digest")
    if retired_in:
        if legacy_present:
            problems.append(f"the legacy side is present although retired_in is {retired_in!r}")
        elif not isinstance(final_digest, str) or final_digest != recorded_legacy:
            problems.append(
                f"final_digest {final_digest!r} does not equal the last recorded digest {recorded_legacy!r}"
            )
    elif not legacy_present:
        problems.append("the legacy side is absent and retired_in is not set")
    elif legacy_digest != recorded_legacy:
        problems.append("the legacy side changed")
        changed.append(
            (legacy_location, str(recorded_legacy), changed_code(root, legacy_location, str(recorded_legacy)))
        )

    snapshot_path = row.get("snapshot_path")
    if snapshot_path and not (root / str(snapshot_path)).exists():
        sha = _removal_commit(root, str(snapshot_path))
        if sha:
            problems.append(f"snapshot_path {snapshot_path} removed or renamed in {sha}")
        else:
            problems.append(f"snapshot_path {snapshot_path} does not resolve; no commit records it")

    if not problems:
        return []

    lines = [f"STOP pair {pair_id}"]
    lines.append(f"  current side: {current_location} ({current_place})")
    lines.append(f"  legacy side: {legacy_location} ({legacy_place})")
    lines.append(f"  recorded current digest: {recorded_current}")
    lines.append(f"  computed current digest: {current_digest or '<absent>'}")
    lines.append(f"  recorded legacy digest: {recorded_legacy}")
    lines.append(f"  computed legacy digest: {legacy_digest or '<absent>'}")
    for problem in problems:
        lines.append(f"  problem: {problem}")
    lines.append("  ledger row as written:")
    for raw_line in raw.splitlines():
        lines.append(f"    {raw_line}")
    for label, _recorded, code in changed:
        lines.append(f"  changed code of {label}:")
        for code_line in code.splitlines():
            lines.append(f"    {code_line}")
    if not changed:
        lines.append("  changed code: (see the problem above)")
    lines.append("  ways to resolve it:")
    lines.append("    1. revise the ledger row if the change altered the departure, and record a new digest;")
    lines.append(
        "    2. if the departure is unchanged, append a restamp with the new digest and a stated reason"
        " (current side only; a preserved legacy side must be restored)."
    )
    return ["\n".join(lines)]


def check(root: str | Path | None = None) -> Result:
    """Check every row of the ledger at `root` against the code in `root`."""
    root = Path(root) if root is not None else root_of()
    pairs_path = root / PAIRS_PATH
    try:
        pairs = json.loads(pairs_path.read_text(encoding="utf-8")) if pairs_path.is_file() else []
    except (OSError, ValueError) as exc:
        return Findings((f"cannot read the list of pairs {PAIRS_PATH}: {exc}",))
    if not isinstance(pairs, list):
        return Findings((f"{PAIRS_PATH}: expected a list of pairs",))

    ledger_path = root / LEDGER_PATH
    try:
        text = ledger_path.read_text(encoding="utf-8")
    except OSError as exc:
        return Findings((f"cannot read the ledger {LEDGER_PATH}: {exc}",))
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return Findings((f"cannot parse the ledger {LEDGER_PATH}: {exc}",))
    rows = data.get("row", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return Findings((f"{LEDGER_PATH}: expected a list of [[row]] tables",))
    unmeasured = sum(1 for row in rows if row.get("measured_consequence") == "unmeasured")
    unknown = sorted(set(data) - {"row"})
    if unknown:
        return Findings((f"{LEDGER_PATH}: unknown top-level field(s) {', '.join(unknown)}",), unmeasured)

    if not pairs:
        return Findings(("STOP: no pair is registered; the list of pairs is empty.",), unmeasured)

    findings: list[str] = []
    pair_ids = [str(pair.get("pair_id", "")) for pair in pairs if isinstance(pair, dict)]
    row_ids = [str(row.get("pair_id", "")) for row in rows]
    for pair_id in pair_ids:
        if pair_id not in row_ids:
            findings.append(f"STOP pair {pair_id}: the pair has no ledger row.")
    for row_id in row_ids:
        if row_id not in pair_ids:
            findings.append(f"STOP pair {row_id}: the ledger has a row for no pair.")
    blocks = _row_blocks(text)
    for index, row in enumerate(rows):
        raw = blocks[index] if index < len(blocks) else _render_row(row)
        findings.extend(_row_findings(root, row, raw))
    if findings:
        return Findings(tuple(findings), unmeasured)
    return Clean({"pairs": len(pairs), "rows": len(rows), "unmeasured": unmeasured})


def main(argv: list[str] | None = None) -> int:
    """Run the check over the repository of this script. Exit 0 when clean, 1 on a stop."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print("usage: ledger_check.py (takes no option)", file=sys.stderr)
        return 2
    result = check()
    if isinstance(result, Clean):
        print(f"unmeasured rows: {result.figures['unmeasured']}")
        print(f"OK: {result.figures['pairs']} pairs and {result.figures['rows']} rows checked")
        return 0
    print(f"unmeasured rows: {result.unmeasured}")
    for finding in result.findings:
        print(finding)
        print()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
