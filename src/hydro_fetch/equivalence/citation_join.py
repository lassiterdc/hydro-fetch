"""Join the declared corpus tests and the triage register, in both directions (DR-11).

A test declares its legacy item in its ``Evidence`` and names its other implementations in
``Evidence.rejected_arms``. This module scans the declared tests under ``tests/equivalence/corpus``
and the committed register and reports:

- a scope-in row that no test cites;
- a cited key that is not exactly one scope-in row with an approval or a stated obvious fact;
- an identical copy (a discard row with ``same_as``) that the kept row's test does not name;
- an adapted copy without a hand-worked case;
- a case whose ``values()`` uses a random generator;
- capability-census gaps in either direction.

``python -m hydro_fetch.equivalence.citation_join [--system NAME]`` checks one system or all and
exits 1 on any finding.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import inspect
import random as _random
import sysconfig
import types
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence import capability_census, register
from hydro_fetch.equivalence.corpus_record import RECORDS, Check, Clean, Findings, Result, Void
from hydro_fetch.equivalence.decorator import Evidence
from hydro_fetch.equivalence.lift_runner import Declaration
from hydro_fetch.equivalence.range_cutter import CorpusError
from hydro_fetch.equivalence.reference_values import load_module_file
from hydro_fetch.markers import promotable

CORPUS = f"{RECORDS}/corpus"
_SKIPPED = {"__init__.py", "conftest.py"}
_RANDOM_NAMES = frozenset(
    {
        "random",
        "rng",
        "rand",
        "randn",
        "randint",
        "randrange",
        "random_sample",
        "uniform",
        "normal",
        "lognormal",
        "beta",
        "binomial",
        "choice",
        "shuffle",
        "permutation",
        "sample",
        "default_rng",
        "RandomState",
        "Generator",
        "seed",
        "getrandbits",
        "rvs",
    }
)


@dataclass(frozen=True)
class CaseDecl:
    """One named case of a declared test: its name and the function that gives its plain values."""

    name: str
    values: Callable[[], Any]


@dataclass(frozen=True)
class Declared:
    """One comparison a corpus test declares."""

    item: str
    capability: str = ""
    source: str = ""
    test: str = ""
    rejected: tuple[str, ...] = ()
    adapted: bool = False
    hand_worked: bool = False
    cases: tuple[CaseDecl, ...] = ()
    supporting: tuple[str, ...] = ()
    lines: tuple[tuple[int, int], ...] = ()

    @property
    def where(self) -> str:
        if self.source and self.test:
            return f"{self.source}:{self.test}"
        return self.test or self.item


@dataclass(frozen=True)
class _RowInfo:
    key: str
    verdict: str
    system: str | None
    same_as: str | None
    approved: bool
    obvious: bool
    row: register.Row | None = None
    owners: tuple[register.Owner, ...] = ()

    @property
    def parts(self) -> bool:
        return self.row is not None and bool(self.row.values.get("parts"))


def _has_hand_worked(value: Any) -> bool:
    if value is None:
        return False
    if callable(value):
        return True
    if isinstance(value, Mapping):
        return bool(value)
    return bool(value)


def _is_random_object(value: Any) -> bool:
    if value is _random or isinstance(value, _random.Random):
        return True
    if isinstance(value, types.ModuleType):
        name = value.__name__
        return name == "numpy.random" or name.startswith("numpy.random.")
    module = getattr(value, "__module__", None) or getattr(type(value), "__module__", "")
    if isinstance(module, str) and (module == "numpy.random" or module.startswith("numpy.random.")):
        return True
    owner = getattr(value, "__self__", None)
    return owner is not None and owner is not value and _is_random_object(owner)


def _code_names(code: types.CodeType) -> set[str]:
    names = set(code.co_names)
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            names |= _code_names(constant)
    return names


def _source_file(function: Any) -> str:
    try:
        source = inspect.getsourcefile(function) or inspect.getfile(function)
    except (TypeError, OSError):
        return ""
    return str(source).replace("\\", "/")


def _is_library(function: Any) -> bool:
    source = _source_file(function)
    if "site-packages" in source or "dist-packages" in source:
        return True
    stdlib = str(sysconfig.get_paths().get("stdlib", "")).replace("\\", "/")
    return bool(stdlib and source.startswith(stdlib) and "/lib/" in source)


def _followable(value: Any, module: str | None) -> bool:
    if isinstance(value, functools.partial):
        return True
    if not inspect.isfunction(value):
        return False
    if module is not None and getattr(value, "__module__", None) == module:
        return True
    return "/corpus/" in _source_file(value)


def _draws_random(function: Any, seen: set[int]) -> bool:
    if id(function) in seen:
        return False
    seen.add(id(function))
    if isinstance(function, functools.partial):
        if _draws_random(function.func, seen):
            return True
        bound = (*function.args, *function.keywords.values())
        return any(_is_random_object(value) or (callable(value) and _draws_random(value, seen)) for value in bound)
    if _is_random_object(function):
        return True
    code = getattr(function, "__code__", None)
    names = _code_names(code) if isinstance(code, types.CodeType) else set()
    if names & _RANDOM_NAMES:
        return True
    if _is_library(function):
        return False
    try:
        closure = inspect.getclosurevars(function)
    except Exception:
        closure = None
    nonlocals = tuple(closure.nonlocals.values()) if closure is not None else ()
    globals_map = getattr(function, "__globals__", {})
    referenced = tuple(globals_map[name] for name in names if name in globals_map)
    module = getattr(function, "__module__", None)
    return any(
        _is_random_object(value) or (_followable(value, module) and _draws_random(value, seen))
        for value in (*referenced, *nonlocals)
    )


def uses_random_generator(function: Callable[..., Any]) -> bool:
    """True when a case's ``values()`` function draws from a random generator."""
    return _draws_random(function, set())


def _module_system(source: str, known: set[str]) -> str | None:
    if not source:
        return None
    path = Path(source)
    if path.parent.name in known:
        return path.parent.name
    return path.stem if path.stem in known else None


def _corpus_files(root: Path) -> list[Path]:
    folder = root / CORPUS
    if not folder.is_dir():
        return []
    found = set(folder.glob("*.py")) | set(folder.glob("*/*.py"))
    return [path for path in sorted(found) if path.name not in _SKIPPED]


def _declared_in(root: Path, path: Path) -> list[Declared]:
    module = load_module_file(path, prefix="_citation_join")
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
        identity = id(local.get("test", value))
        if identity in seen:
            continue
        seen.add(identity)
        found.append(
            Declared(
                item=evidence.key,
                capability=evidence.rejected_arms.capability,
                source=source,
                test=name,
                rejected=tuple(evidence.rejected_arms.keys),
                adapted=bool(declaration.adapted),
                hand_worked=_has_hand_worked(local.get("hand_worked")),
                cases=tuple(CaseDecl(str(case_name), case.values) for case_name, case in declaration.cases.items()),
                supporting=tuple(declaration.supporting),
                lines=declaration.lines,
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


def declared(root: Path) -> list[Declared]:
    """Every comparison the corpus tests of the repository at ``root`` declare."""
    found, errors = _scan(Path(root))
    if errors:
        raise CorpusError("; ".join(errors))
    return found


def supporting(root: Path) -> set[str]:
    """Every supporting range key that a declared corpus test names."""
    return {key for counter in declared(root) for key in counter.supporting}


def _rows(root: Path) -> list[_RowInfo]:
    found: list[_RowInfo] = []
    for legacy_path, file in register.register_files(root).items():
        for row in register.read_file(file, legacy_path):
            gate = row.values.get("gate", {})
            approved = isinstance(gate, dict) and all(str(gate.get(name, "")).strip() for name in ("date", "quote"))
            found.append(
                _RowInfo(
                    key=row.item.key,
                    verdict=str(row.get("verdict") or ""),
                    system=str(row.get("system")) if row.get("system") else None,
                    same_as=str(row.get("same_as")) if row.get("same_as") else None,
                    approved=approved,
                    obvious=bool(row.get("obvious")),
                    row=row,
                    owners=tuple(register.owners(row)),
                )
            )
    return found


def _by_key(rows: Iterable[_RowInfo]) -> dict[str, list[_RowInfo]]:
    found: dict[str, list[_RowInfo]] = {}
    for row in rows:
        found.setdefault(row.key, []).append(row)
    return found


def _covered_units(declared_test: Declared, row: _RowInfo) -> tuple[register.Owner, ...] | None:
    """The owner units a comparison covers in its row, or None when its lines cover none."""
    if row.row is None:
        return None
    return register.covered_units(row.row, declared_test.lines)


def _declared_system(declared_test: Declared, known: set[str], by_key: dict[str, list[_RowInfo]]) -> str | None:
    matches = by_key.get(declared_test.item, [])
    if len(matches) == 1 and matches[0].row is not None:
        owner = register.owner_of(matches[0].row, declared_test.lines)
        if owner is not None and owner.system is not None:
            return owner.system
    from_source = _module_system(declared_test.source, known)
    if from_source is not None:
        return from_source
    return matches[0].system if len(matches) == 1 else None


def _in_system(declared_test: Declared, system: str | None, known: set[str], by_key: dict[str, list[_RowInfo]]) -> bool:
    if system is None:
        return True
    return _declared_system(declared_test, known, by_key) == system


def _capability_findings(
    rows: list[_RowInfo],
    declarations: list[Declared],
    by_key: dict[str, list[_RowInfo]],
    system: str | None,
) -> list[str]:
    claims: dict[str, set[str]] = {}
    for entry in declarations:
        key = entry.capability
        claims.setdefault(key, set()).update({entry.item, *entry.rejected})
    if system is None:
        keys = [row.key for row in rows]
    else:
        chosen: set[str] = set()
        for row in rows:
            if row.verdict == "scope-in" and (
                row.system == system or any(owner.system == system for owner in row.owners)
            ):
                chosen.add(row.key)
            elif row.verdict in ("discard", "scope-out"):
                kept = by_key.get(row.same_as or "", [])
                if len(kept) == 1 and kept[0].system == system:
                    chosen.add(row.key)
        for entry in declarations:
            chosen.add(entry.item)
            chosen.update(entry.rejected)
        keys = sorted(chosen)
    verdicts = {
        row.key: row.verdict for row in rows if row.key in set(keys) and row.verdict in ("discard", "scope-out")
    }
    result = capability_census.census(keys, claims, verdicts)
    if isinstance(result, Void):
        return [f"capability census: {result.cause}"]
    findings = [f"{key}: no declared capability claims this item" for key in result.unclaimed]
    findings.extend(f"capability {name!r}: claims no existing item" for name in result.empty)
    return findings


@promotable("equivalence")
def check(
    root: Path,
    system: str | None = None,
    declarations: Iterable[Declared] | None = None,
) -> Result:
    """Report every DR-11 finding for one system or all of the repository at ``root``."""
    root = Path(root)
    try:
        rows = _rows(root)
    except CorpusError as error:
        return Findings((str(error),))
    if declarations is None:
        found, errors = _scan(root)
    else:
        found, errors = list(declarations), []
    findings = list(errors)
    known: set[str] = set()
    with contextlib.suppress(CorpusError, OSError):
        known = register.systems(root)
    if system is not None and known and system not in known:
        return Findings((f"unknown system {system!r}",))
    by_key = _by_key(rows)
    selected = [entry for entry in found if _in_system(entry, system, known, by_key)]
    cited = {entry.item for entry in selected}

    in_scope_rows = [
        row
        for row in rows
        if row.verdict == "scope-in"
        and (system is None or row.system == system or any(owner.system == system for owner in row.owners))
    ]
    for row in in_scope_rows:
        if not row.parts:
            if row.key not in cited:
                findings.append(f"{row.key}: no test cites this scope-in row")
            continue
        units = [owner for owner in row.owners if system is None or owner.system == system]
        for unit in units:
            covered = False
            for entry in selected:
                if entry.item != row.key:
                    continue
                covered_units = _covered_units(entry, row)
                if covered_units is not None and unit in covered_units:
                    covered = True
                    break
            if not covered:
                findings.append(
                    f"{row.key}: no comparison of lines {register.lines_text(unit.lines)} for {unit.system}"
                )

    for entry in selected:
        matches = by_key.get(entry.item, [])
        if len(matches) != 1:
            findings.append(
                f"{entry.where}: cited key {entry.item} is not exactly one scope-in row with an approval or a "
                f"stated obvious fact: {len(matches)} register row(s)"
            )
            continue
        row = matches[0]
        if row.verdict != "scope-in":
            findings.append(
                f"{entry.where}: cited key {entry.item} is not exactly one scope-in row with an approval or a "
                f"stated obvious fact: its verdict is {row.verdict!r}"
            )
        elif not row.approved and not row.obvious:
            findings.append(
                f"{entry.where}: cited key {entry.item} is not exactly one scope-in row with an approval or a "
                "stated obvious fact: it carries neither"
            )
        if row.row is not None and row.verdict == "scope-in":
            resolved = register.owner_of(row.row, entry.lines)
            text = register.lines_text(entry.lines) if entry.lines else "the kept lines"
            if resolved is None:
                findings.append(f"{entry.where}: {text} of {entry.item} do not belong to one system")
            elif register.covered_units(row.row, entry.lines) is None:
                findings.append(f"{entry.where}: {text} of {entry.item} name no part or kept lines of the row")
    by_case: dict[tuple[str, str], list[Declared]] = {}
    for entry in selected:
        for case in entry.cases:
            by_case.setdefault((entry.item, case.name), []).append(entry)
    for (item, case_name), entries in sorted(by_case.items()):
        seen: dict[tuple[tuple[int, int], ...], Declared] = {}
        for entry in entries:
            seen.setdefault(entry.lines, entry)
        if len(seen) > 1:
            described = "; ".join(
                f"{register.lines_text(lines) if lines else 'kept lines'} at {owner.where}"
                for lines, owner in sorted(seen.items())
            )
            findings.append(
                f"{entries[0].where}: case name {case_name!r} of {item} is used twice with different lines: {described}"
            )

    for row in rows:
        if row.verdict != "discard" or not row.same_as:
            continue
        if system is not None:
            kept = by_key.get(row.same_as, [])
            if not (len(kept) == 1 and kept[0].system == system):
                continue
        kept_tests = [entry for entry in selected if entry.item == row.same_as]
        if not any(row.key in entry.rejected for entry in kept_tests):
            findings.append(f"{row.key}: the test citing {row.same_as} does not name this identical copy")

    for entry in selected:
        if entry.adapted and not entry.hand_worked:
            findings.append(f"{entry.where}: adapted copy of {entry.item} has no hand-worked case")
        for case in entry.cases:
            if uses_random_generator(case.values):
                findings.append(f"{entry.where}: case {case.name!r} values() uses a random generator")

    findings.extend(_capability_findings(rows, selected, by_key, system))
    if findings:
        return Findings(tuple(findings))
    return Clean(
        {
            "citations": len(selected),
            "scope_in": len(in_scope_rows),
            "capabilities": len({e.capability for e in selected}),
        }
    )


JOIN_CHECK = Check("citation join", "corpus record", check)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Join the declared corpus tests and the register.")
    parser.add_argument("--system", help="a registered system name")
    arguments = parser.parse_args(argv)
    result = check(Path.cwd(), arguments.system)
    if isinstance(result, Clean):
        print(
            f"clean: {result.figures['scope_in']} scope-in row(s), "
            f"{result.figures['citations']} citation(s), {result.figures['capabilities']} capability(ies)"
        )
        return 0
    print(*result.findings if isinstance(result, Findings) else [result], sep="\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
