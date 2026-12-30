"""Report the legacy Python lines that no declared case reaches (DR-15).

``reach`` runs every case of the declared corpus tests, traces the lines executed in the legacy
texts, and compares them with the lines that can run: the line numbers carrying bytecode in the
text the lift compiles. An unreached line needs a written reason in
``tests/equivalence/unreached/{system}.toml``::

    [[line]]
    path = "_old_code_to_refactor/local/example.py"
    line = 42
    reason = "the branch handles a missing file, which no case builds"

An entry for a line that is reached, or for a line that cannot run in the system's Python texts, is
refused. Shell scripts and child processes cannot be traced and are listed apart as not measured; a
Python text that cannot be read, parsed or run is a finding. For an adapted text its line numbers
are mapped back to the legacy file through the diff, leaving out inserted lines.

The cases are run by the lift directly, without the corpus conftest's calculation settings (xarray
and dask options); only the process settings of ``environment run`` apply. A line's reach is
therefore measured under the default calculation settings unless the lifted text sets them itself.
Both one system and all systems run every declared case, so a ``--system`` report only filters the
same measurement to that system's lines and reasons file.

``python -m hydro_fetch.equivalence.reach [--system NAME]`` checks one system or all and exits 1 on
any finding.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import inspect
import sys
import threading
import tomllib
import types
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import lift_runner, register
from hydro_fetch.equivalence.corpus_record import RECORDS, Check, Clean, Findings, Result, parse_key
from hydro_fetch.equivalence.decorator import Evidence
from hydro_fetch.equivalence.lift_runner import Declaration
from hydro_fetch.equivalence.range_cutter import CorpusError
from hydro_fetch.equivalence.reference_values import load_module_file
from hydro_fetch.markers import promotable

CORPUS = f"{RECORDS}/corpus"
UNREACHED = f"{RECORDS}/unreached"
FIELDS = ("path", "line", "reason")
_SKIPPED = {"__init__.py", "conftest.py"}
_SHELL_SUFFIXES = (".sh", ".bash")
_PROCESS_EVENTS = (
    "os.fork",
    "os.posix_spawn",
    "os.exec",
    "os.spawn",
    "os.system",
    "subprocess.Popen",
)


@dataclass(frozen=True)
class Declared:
    """One test the corpus declares: its legacy item, its declaration and its picker."""

    item: str
    system: str | None
    source: str
    test: str
    declaration: Declaration
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]]


@dataclass(frozen=True)
class Entry:
    """One written reason: the legacy file and line, and why no declared case reaches it."""

    path: str
    line: int
    reason: str


@dataclass(frozen=True)
class Line:
    """One legacy line, named by its file and line number."""

    path: str
    line: int


@dataclass(frozen=True)
class NotMeasuredItem:
    """One item the report cannot trace, and why."""

    key: str
    cause: str


@dataclass(frozen=True)
class Refused:
    """One written reason that is refused, and why."""

    path: str
    line: int
    cause: str


@dataclass(frozen=True)
class Report:
    """What one run of :func:`report` found for one system or all."""

    system: str | None
    reached: int = 0
    unreached: tuple[Line, ...] = ()
    excused: tuple[Line, ...] = ()
    refused: tuple[Refused, ...] = ()
    not_measured: tuple[NotMeasuredItem, ...] = ()
    findings: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Row:
    key: str
    path: str
    verdict: str
    system: str
    row: register.Row | None = None
    owners: tuple[register.Owner, ...] = ()


class _Watch:
    """Whether a child process was created while a trace was active."""

    __slots__ = ("spawned",)

    def __init__(self) -> None:
        self.spawned = False


_WATCH_LOCK = threading.Lock()
_WATCHES: set[_Watch] = set()
_AUDIT_INSTALLED = False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if not event.startswith(_PROCESS_EVENTS):
        return
    with _WATCH_LOCK:
        watches = tuple(_WATCHES)
    for watch in watches:
        watch.spawned = True


def _install_audit() -> None:
    global _AUDIT_INSTALLED
    if _AUDIT_INSTALLED:
        return
    with _WATCH_LOCK:
        if not _AUDIT_INSTALLED:
            sys.addaudithook(_audit)
            _AUDIT_INSTALLED = True


def _corpus_files(root: Path) -> list[Path]:
    folder = root / CORPUS
    if not folder.is_dir():
        return []
    found = set(folder.glob("*.py")) | set(folder.glob("*/*.py"))
    return [path for path in sorted(found) if path.name not in _SKIPPED]


def _declared_in(root: Path, path: Path) -> list[Declared]:
    module = load_module_file(path, prefix="_reach")
    source = path.relative_to(root).as_posix()
    found: list[Declared] = []
    seen: set[int] = set()
    for name, value in vars(module).items():
        if not inspect.isfunction(value):
            continue
        try:
            closure = inspect.getclosurevars(value)
        except (TypeError, ValueError):
            continue
        local = closure.nonlocals
        evidence = local.get("evidence")
        declaration = local.get("declaration")
        if not isinstance(evidence, Evidence) or not isinstance(declaration, Declaration):
            continue
        if id(value) in seen:
            continue
        seen.add(id(value))
        picker = local.get("test", value)
        found.append(
            Declared(
                item=evidence.key,
                system=None,
                source=source,
                test=name,
                declaration=declaration,
                picker=picker,
            )
        )
    return found


def _scan(root: Path) -> tuple[list[Declared], list[str]]:
    declarations: list[Declared] = []
    errors: list[str] = []
    for path in _corpus_files(root):
        try:
            declarations.extend(_declared_in(root, path))
        except Exception as error:  # a module that cannot run is a finding, not a crash
            relative = path.relative_to(root).as_posix()
            errors.append(f"{relative}: cannot be read for declared tests: {type(error).__name__}: {error}")
    return declarations, errors


def _rows(root: Path) -> tuple[list[_Row], list[str]]:
    rows: list[_Row] = []
    findings: list[str] = []
    for legacy_path, file in register.register_files(root).items():
        try:
            read = register.read_file(file, legacy_path)
        except CorpusError as error:
            findings.append(str(error))
            continue
        for row in read:
            rows.append(
                _Row(
                    key=row.item.key,
                    path=row.item.path,
                    verdict=str(row.get("verdict") or "").strip(),
                    system=str(row.get("system") or "").strip(),
                    row=row,
                    owners=tuple(register.owners(row)),
                )
            )
    return rows, findings


def _known_systems(root: Path) -> set[str]:
    try:
        return register.systems(root)
    except (CorpusError, OSError):
        return set()


def _module_system(source: str, known: set[str]) -> str:
    path = Path(source)
    if path.parent.name in known:
        return path.parent.name
    if path.stem in known:
        return path.stem
    if path.parent.name and path.parent.name != "corpus":
        return path.parent.name
    return path.stem


def _resolved_system(
    entry: Declared,
    known: set[str],
    rows_by_key: Mapping[str, list[_Row]],
) -> str | None:
    if entry.system is not None:
        return entry.system
    matches = rows_by_key.get(entry.item, [])
    for row in matches:
        if row.row is not None and row.verdict == "scope-in":
            owner = register.owner_of(row.row, entry.declaration.lines)
            if owner is not None and owner.system:
                return owner.system
    if not entry.source:
        return None
    path = Path(entry.source)
    if path.parent.name in known:
        return path.parent.name
    if path.stem in known:
        return path.stem
    systems = {row.system for row in matches if row.system}
    if len(systems) == 1:
        return next(iter(systems))
    return _module_system(entry.source, known)


@promotable("equivalence")
def declared(root: Path) -> list[Declared]:
    """Every test the corpus of the repository at ``root`` declares, with its system."""
    root = Path(root)
    found, errors = _scan(root)
    if errors:
        raise CorpusError("; ".join(errors))
    known = _known_systems(root)
    rows, _ = _rows(root)
    rows_by_key: dict[str, list[_Row]] = {}
    for row in rows:
        rows_by_key.setdefault(row.key, []).append(row)
    resolved = []
    for entry in found:
        name = _resolved_system(entry, known, rows_by_key)
        resolved.append(
            Declared(
                item=entry.item,
                system=name,
                source=entry.source,
                test=entry.test,
                declaration=entry.declaration,
                picker=entry.picker,
            )
        )
    return resolved


@promotable("equivalence")
def runnable_lines(text: str, first: int = 1, path: str = "<text>") -> set[int]:
    """The line numbers of a Python text that can run: every line that carries bytecode."""
    code = _compiled(text, first, path)
    return _code_lines(code)


def _compiled(text: str, first: int, path: str) -> types.CodeType:
    return compile("\n" * (first - 1) + text, path, "exec", dont_inherit=True)


def _codes(code: types.CodeType) -> Iterator[types.CodeType]:
    yield code
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            yield from _codes(constant)


def _code_lines(code: types.CodeType) -> set[int]:
    lines = {line for _, _, line in code.co_lines() if line}
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            lines |= _code_lines(constant)
    return lines


def _legacy_map(stored: str, adapted: str, first: int) -> dict[int, int]:
    """Map each adapted file line that has a legacy counterpart back to the legacy file line.

    An inserted line has no counterpart and is left out; an ``equal`` or ``replace`` block maps
    line by line up to its shorter side.
    """
    mapping: dict[int, int] = {}
    matcher = difflib.SequenceMatcher(a=stored.splitlines(), b=adapted.splitlines(), autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag not in ("equal", "replace"):
            continue
        for offset in range(min(i2 - i1, j2 - j1)):
            mapping[first + j1 + offset] = first + i1 + offset
    return mapping


@contextlib.contextmanager
def _tracing(paths: set[str], watch: _Watch | None = None) -> Iterator[set[tuple[str, types.CodeType, int]]]:
    executed: set[tuple[str, types.CodeType, int]] = set()
    previous = sys.gettrace()
    previous_threading = threading.gettrace()
    set_all = getattr(threading, "settrace_all_threads", None)

    def local(frame: types.FrameType, event: str, arg: Any) -> Any:
        if event == "line":
            executed.add((frame.f_code.co_filename, frame.f_code, frame.f_lineno))
        return local

    def overall(frame: types.FrameType, event: str, arg: Any) -> Any:
        if event == "call" and frame.f_code.co_filename in paths:
            return local
        return None

    _install_audit()
    if watch is not None:
        with _WATCH_LOCK:
            _WATCHES.add(watch)
    if set_all is not None:
        set_all(overall)
    else:
        sys.settrace(overall)
        threading.settrace(overall)
    try:
        yield executed
    finally:
        if set_all is not None:
            set_all(previous_threading)
            sys.settrace(previous)
        else:
            sys.settrace(previous)
            threading.settrace(previous_threading)
        if watch is not None:
            with _WATCH_LOCK:
                _WATCHES.discard(watch)


@promotable("equivalence")
def unreached_file(root: Path, system: str) -> Path:
    """The reasons file of one system."""
    return Path(root) / UNREACHED / f"{system}.toml"


@promotable("equivalence")
def read_entries(path: Path) -> list[Entry]:
    """Read the written reasons of one system; a missing file holds none."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise CorpusError(f"{path}: {error}") from error
    if not isinstance(data, dict):
        raise CorpusError(f"{path}: expected a table")
    if unknown := sorted(set(data) - {"line"}):
        raise CorpusError(f"{path}: unknown field(s): {unknown}")
    tables = data.get("line", [])
    if not isinstance(tables, list):
        raise CorpusError(f"{path}: line must be an array of tables")
    entries = []
    for table in tables:
        if not isinstance(table, dict):
            raise CorpusError(f"{path}: each line entry must be a table")
        if unknown := sorted(set(table) - set(FIELDS)):
            raise CorpusError(f"{path}: unknown field(s): {unknown}")
        entry_path = table.get("path")
        number = table.get("line")
        reason = table.get("reason")
        if not isinstance(entry_path, str) or not entry_path:
            raise CorpusError(f"{path}: path must be a non-empty string")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise CorpusError(f"{path}: line must be a positive integer")
        if not isinstance(reason, str):
            raise CorpusError(f"{path}: reason must be a string")
        entries.append(Entry(entry_path, number, reason.strip()))
    return entries


def _non_python_cause(path: str) -> str:
    return "shell script" if path.endswith(_SHELL_SUFFIXES) else "not a Python text"


def _key_system(
    key: str,
    item_path: str,
    rows: list[_Row],
    declaration_systems: Mapping[str, set[str]],
) -> str | None:
    exact = {row.system for row in rows if row.key == key and row.verdict == "scope-in" and row.system}
    if len(exact) == 1:
        return next(iter(exact))
    same_file = {row.system for row in rows if row.path == item_path and row.verdict == "scope-in" and row.system}
    if len(same_file) == 1:
        return next(iter(same_file))
    cited = {name for name in declaration_systems.get(key, set()) if name}
    if cited:
        return sorted(cited)[0]
    return None


@promotable("equivalence")
def report(
    root: Path,
    system: str | None = None,
    declarations: Iterable[Declared] | None = None,
) -> Report:
    """Trace every declared case and report the unreached lines of one system or all."""
    root = Path(root)
    findings: list[str] = []
    try:
        manifest = cr.read_manifest(root)
    except CorpusError as error:
        return Report(system=system, findings=(str(error),))
    files = manifest.get("files", {})
    rows, row_findings = _rows(root)
    findings.extend(row_findings)
    known = _known_systems(root)
    if declarations is None:
        found, errors = _scan(root)
        findings.extend(errors)
    else:
        found = list(declarations)
    if system is not None and known and system not in known:
        findings.append(f"unknown system {system!r}")
        return Report(system=system, findings=tuple(findings))
    rows_by_key: dict[str, list[_Row]] = {}
    for row in rows:
        rows_by_key.setdefault(row.key, []).append(row)
    resolved = [(entry, _resolved_system(entry, known, rows_by_key) or system) for entry in found]
    valid: list[tuple[Declared, str | None]] = []
    for entry, name in resolved:
        try:
            parse_key(entry.item)
            for key in entry.declaration.supporting:
                parse_key(key)
        except CorpusError as error:
            findings.append(f"{entry.source}:{entry.test}: {error}")
            continue
        valid.append((entry, name))
    resolved = valid
    declaration_systems: dict[str, set[str]] = {}
    for entry, name in resolved:
        if name is None:
            continue
        for key in (entry.item, *entry.declaration.supporting):
            declaration_systems.setdefault(key, set()).add(name)
    systems = sorted(
        {*known}
        | {row.system for row in rows if row.system}
        | {owner.system for row in rows for owner in row.owners if owner.system}
        | {name for _, name in resolved if name}
    )
    selected = resolved

    row_by_key: dict[str, _Row] = {}
    for row in rows:
        row_by_key.setdefault(row.key, row)

    universe: dict[str, set[str]] = {}
    for name in systems:
        keys = {
            row.key for row in rows if row.verdict == "scope-in" and any(owner.system == name for owner in row.owners)
        }
        for entry, declared_system in selected:
            if declared_system == name:
                keys.add(entry.item)
                keys.update(entry.declaration.supporting)
        universe[name] = keys

    def _owned_lines(key: str, name: str) -> set[int] | None:
        row = row_by_key.get(key)
        if row is not None and row.verdict == "scope-in":
            owned: set[int] = set()
            for owner in row.owners:
                if owner.system == name:
                    for first, last in owner.lines:
                        owned.update(range(first, last + 1))
            return owned or None
        citing = {
            declared_system
            for entry, declared_system in selected
            if declared_system is not None and (key == entry.item or key in entry.declaration.supporting)
        }
        if not citing:
            return None
        target = _key_system(key, parse_key(key).path, rows, declaration_systems)
        owner = target if target in citing else sorted(citing)[0]
        if owner != name:
            return None
        item = parse_key(key)
        return set(range(item.first, item.last + 1))

    can_run: dict[str, set[int]] = {}
    blocked: dict[str, str] = {}
    untraced: dict[str, str] = {}
    child_process: dict[str, str] = {}
    executed: set[tuple[str, int]] = set()
    all_keys = sorted({key for keys in universe.values() for key in keys})
    trace_paths = {parse_key(key).path for key in all_keys}
    for entry, _ in selected:
        item = parse_key(entry.item)
        info = files.get(item.path)
        if info is None:
            blocked.setdefault(entry.item, "not in the manifest")
            for key in entry.declaration.supporting:
                blocked.setdefault(key, f"supporting text of {entry.item}, which is not in the manifest")
            continue
        if info.get("kind") != "python":
            untraced.setdefault(entry.item, _non_python_cause(item.path))
            support_cause = (
                "child process of a shell script"
                if item.path.endswith(_SHELL_SUFFIXES)
                else "supporting step of a text that cannot be traced"
            )
            for key in entry.declaration.supporting:
                untraced.setdefault(key, support_cause)
            continue
        keys = (*entry.declaration.supporting, entry.item)
        try:
            stored_reads, _ = lift_runner._read_texts(root, keys, use_adapted=False)
            running_reads = (
                lift_runner._read_texts(root, keys, use_adapted=True)[0] if entry.declaration.adapted else stored_reads
            )
        except Exception as error:
            cause = f"its texts cannot be read: {type(error).__name__}: {error}"
            for key in keys:
                blocked.setdefault(key, cause)
            continue
        parsed = True
        computed: list[tuple[str, str, set[int], dict[int, int] | None, types.CodeType]] = []
        for (_, stored_text), (run_item, running_text) in zip(stored_reads, running_reads, strict=True):
            try:
                code = _compiled(running_text, run_item.first, run_item.path)
                lines = _code_lines(code)
            except (SyntaxError, ValueError) as error:
                blocked.setdefault(run_item.key, f"its text does not parse as Python: {error}")
                parsed = False
                continue
            mapping = None
            if running_text != stored_text:
                mapping = _legacy_map(stored_text, running_text, run_item.first)
            computed.append((run_item.key, run_item.path, lines, mapping, code))
        if not parsed:
            for key in keys:
                blocked.setdefault(key, "a text it runs does not parse as Python")
            continue
        code_map: dict[tuple[str, types.CodeType], tuple[str, dict[int, int] | None]] = {}
        for key, item_path, lines, mapping, code in computed:
            mapped = lines if mapping is None else {mapping[line] for line in lines if line in mapping}
            can_run.setdefault(key, set()).update(mapped)
            for nested in _codes(code):
                code_map[(nested.co_filename, nested)] = (item_path, mapping)
        watch = _Watch()
        failed: str | None = None
        with _tracing(trace_paths, watch) as traced:
            try:
                for case_name in list(entry.declaration.cases):
                    lift_runner.run_lift(root, entry.declaration, entry.picker, case=case_name)
            except Exception as error:
                failed = f"a case could not run: {type(error).__name__}: {error}"
        for filename, code, line in traced:
            target = code_map.get((filename, code))
            if target is None:
                continue
            path, mapping = target
            if mapping is None:
                executed.add((path, line))
            elif (legacy := mapping.get(line)) is not None:
                executed.add((path, legacy))
        if watch.spawned:
            child_process.setdefault(entry.item, "child process")
        if failed is not None:
            for key in keys:
                blocked.setdefault(key, failed)

    for key in all_keys:
        if key in blocked or key in can_run or key in untraced:
            continue
        item = parse_key(key)
        info = files.get(item.path)
        if info is None:
            blocked[key] = "not in the manifest"
            continue
        if info.get("kind") != "python":
            untraced[key] = _non_python_cause(item.path)
            continue
        try:
            reads, _ = lift_runner._read_texts(root, [key], use_adapted=False)
        except Exception as error:
            blocked[key] = f"its stored text cannot be read: {type(error).__name__}: {error}"
            continue
        for text_item, running in reads:
            try:
                can_run.setdefault(key, set()).update(runnable_lines(running, text_item.first, text_item.path))
            except (SyntaxError, ValueError) as error:
                blocked[key] = f"its text does not parse as Python: {error}"

    unreached: list[Line] = []
    excused: list[Line] = []
    refused: list[Refused] = []
    not_measured: list[NotMeasuredItem] = []
    measured_paths: set[str] = set()
    checked = [system] if system is not None else systems

    if system is None:
        folder = root / UNREACHED
        if folder.is_dir():
            for path in sorted(folder.glob("*.toml")):
                if path.stem not in systems:
                    findings.append(f"{path.relative_to(root).as_posix()}: {path.stem!r} is not a registered system")

    reported_blocked: set[str] = set()
    reported_not_measured: set[tuple[str, str]] = set()
    for name in checked:
        rel = f"{UNREACHED}/{name}.toml"
        try:
            entries = read_entries(root / rel)
        except CorpusError as error:
            findings.append(str(error))
            entries = []
        needed: set[tuple[str, int]] = set()
        for key in sorted(universe.get(name, set())):
            owned = _owned_lines(key, name)
            if not owned:
                continue
            if key in blocked:
                if key not in reported_blocked:
                    reported_blocked.add(key)
                    findings.append(f"{key}: {blocked[key]}")
                continue
            child = child_process.get(key)
            if child is not None:
                marker = (key, child)
                if marker not in reported_not_measured:
                    reported_not_measured.add(marker)
                    not_measured.append(NotMeasuredItem(key, child))
            lines = can_run.get(key)
            if lines is not None:
                path = parse_key(key).path
                measured_paths.add(path)
                reached_here = {line for p, line in executed if p == path}
                for line in (lines & owned) - reached_here:
                    needed.add((path, line))
                continue
            cause = untraced.get(key)
            if cause is not None:
                marker = (key, cause)
                if marker not in reported_not_measured:
                    reported_not_measured.add(marker)
                    not_measured.append(NotMeasuredItem(key, cause))
                continue
            if key not in reported_blocked:
                reported_blocked.add(key)
                findings.append(f"{key}: no traceable text")
        covered: set[tuple[str, int]] = set()
        seen: set[tuple[str, int]] = set()
        for entry in entries:
            where = (entry.path, entry.line)
            if where in seen:
                findings.append(f"{entry.path}:{entry.line}: listed twice in {rel}")
                continue
            seen.add(where)
            if where in executed:
                findings.append(f"{entry.path}:{entry.line}: a reason is written in {rel} for a line that is reached")
                refused.append(Refused(entry.path, entry.line, "reached"))
            elif where not in needed:
                findings.append(
                    f"{entry.path}:{entry.line}: the entry in {rel} names no unreached line of system {name}"
                )
                refused.append(Refused(entry.path, entry.line, "no unreached line"))
            elif not entry.reason:
                findings.append(f"{entry.path}:{entry.line}: the entry in {rel} has no reason")
                covered.add(where)
            else:
                covered.add(where)
                excused.append(Line(entry.path, entry.line))
        for path, line in sorted(needed - covered):
            findings.append(f"{path}:{line}: not reached by any declared case and has no reason in {rel}")
            unreached.append(Line(path, line))

    reached = len({(path, line) for path, line in executed if path in measured_paths})
    return Report(
        system=system,
        reached=reached,
        unreached=tuple(unreached),
        excused=tuple(excused),
        refused=tuple(refused),
        not_measured=tuple(not_measured),
        findings=tuple(findings),
    )


@promotable("equivalence")
def check(root: Path, system: str | None = None, declarations: Iterable[Declared] | None = None) -> Result:
    """Report every DR-15 finding for one system or all of the repository at ``root``."""
    outcome = report(root, system, declarations)
    if outcome.findings:
        return Findings(outcome.findings)
    return Clean(
        {
            "reached": outcome.reached,
            "excused": len(outcome.excused),
            "not_measured": tuple(f"{entry.key}: {entry.cause}" for entry in outcome.not_measured),
        }
    )


REACH_CHECK = Check("reach", "corpus record", check)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report the legacy Python lines that no declared case reaches.")
    parser.add_argument("--system", help="a registered system name")
    arguments = parser.parse_args(argv)
    outcome = report(Path.cwd(), arguments.system)
    for entry in outcome.not_measured:
        print(f"not measured: {entry.key} ({entry.cause})")
    if outcome.findings:
        print(*outcome.findings, sep="\n")
        return 1
    print(
        f"clean: {outcome.reached} line(s) reached, {len(outcome.excused)} unreached with a reason, "
        f"{len(outcome.not_measured)} not measured"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
