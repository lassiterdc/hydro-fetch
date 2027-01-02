"""Decide a release from the released systems' corpus tests and evidence.

A system is released when it has at least one plan and all its plans are complete. That state is
the ``complete`` field of ``tests/equivalence/register/systems.toml``; a person preparing a release
runs ``release_check --planning DIR`` to compare the field with the planning records and
``--write`` to update it, because CI cannot read the records.

The check runs the corpus itself in the locked test environment and reads the run report, never
pytest's exit code. For each released system it checks the whole inventory (every scope-in row
and all its declared cases) against the tests that ran, and four kinds of evidence: a VOID, a
missing, outdated or damaged stored value, an old-against-today difference without a ruling, and
an old text that never ran and has no ruling. Every other system is printed with its waiting and
evidence counts. With ``--tag``, HISTORY.md must name every unreleased system for that version. The
site of a version leaves out the passages of ``docs/`` about an unreleased system, so only their
marks are checked, and a trial version (``rc``) only reports a wrong one. The README is part of the
package and is shown whole: no passage of it may be about an unreleased system or need one, and its
words are searched for the names. It stops a trial version as well.
"""

from __future__ import annotations

import argparse
import inspect
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import yaml

from hydro_fetch.equivalence import environment, reference_values, register, rulings
from hydro_fetch.equivalence.corpus_record import RECORDS
from hydro_fetch.equivalence.decorator import Evidence
from hydro_fetch.equivalence.lift_runner import Declaration
from hydro_fetch.equivalence.range_cutter import CorpusError
from hydro_fetch.equivalence.red_on_arrival import RunReport, report_path

CORPUS = f"{RECORDS}/corpus"
_SKIPPED = {"__init__.py", "conftest.py"}
_HISTORY = "HISTORY.md"
_DOC_FILE = "README.md"
_DOC_FOLDER = "docs"
_PASSAGES = Path("scripts", "docs", "passages.py")
_TRIAL_TAG = re.compile(r"rc\d+$")
_COUNTS = ("passed", "waiting", "retrofit", "skipped", "VOID", "failed", "accepted_corrections")


@dataclass(frozen=True)
class DeclaredTest:
    """One decorated corpus test: its declaration, its picker and the case it runs."""

    item: str
    test: str
    source: str
    declaration: Declaration
    picker: Callable[..., Any]
    case: str
    system: str | None
    chain_systems: tuple[str, ...] | None = None
    owners: tuple[register.Owner, ...] = ()


@dataclass(frozen=True)
class SystemOutcome:
    """What the release check found for one system."""

    name: str
    complete: bool
    counts: Mapping[str, int]
    stored: int
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Decision:
    """The release decision: stopping problems, printed lines, and one outcome per system."""

    stops: tuple[str, ...] = ()
    reports: tuple[str, ...] = ()
    systems: tuple[SystemOutcome, ...] = ()

    @property
    def passes(self) -> bool:
        """True when nothing stops the release."""
        return not self.stops


@dataclass(frozen=True)
class _Row:
    key: str
    verdict: str
    system: str | None
    row: register.Row | None = None
    owners: tuple[register.Owner, ...] = ()

    @property
    def parts(self) -> bool:
        return self.row is not None and bool(self.row.values.get("parts"))


def planning_complete(planning: Path, system: str) -> bool:
    """Whether a system has at least one plan and all its plans are complete under ``planning``."""
    folder = Path(planning) / system / "records"
    if not folder.is_dir():
        return False
    plans = sorted(folder.glob("plan-*.yaml"))
    if not plans:
        return False
    completed: list[bool] = []
    for path in plans:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ValueError(f"{path}: {error}") from error
        except yaml.YAMLError as error:
            raise ValueError(f"{path}: cannot be read as YAML: {error}") from error
        if not isinstance(data, dict):
            raise ValueError(f"{path}: a plan record must be a mapping")
        value = data.get("completed")
        if type(value) is not bool:
            raise ValueError(f"{path}: completed must be true or false")
        completed.append(value)
    return all(completed)


def _module_system(source: str, known: set[str]) -> str | None:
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


def _declared_tests(
    root: Path,
    known: set[str],
    row_system: Mapping[str, str | register.Row | None],
) -> tuple[list[DeclaredTest], list[str]]:
    found: list[DeclaredTest] = []
    errors: list[str] = []
    for path in _corpus_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            module = reference_values.load_module_file(path, prefix="_release_check")
        except Exception as error:
            errors.append(f"{relative}: cannot be read for declared tests: {type(error).__name__}: {error}")
            continue
        declared_chains = getattr(module, "CHAINS", None)
        chains_table = declared_chains if isinstance(declared_chains, dict) else {}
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
            picker = local.get("test", value)
            if not callable(picker):
                picker = value
            cases = tuple(declaration.cases)
            if not cases:
                continue
            selected = local.get("case")
            case = selected if isinstance(selected, str) and selected in declaration.cases else cases[0]
            mapped = row_system.get(evidence.key)
            owners: tuple[register.Owner, ...] = ()
            system: str | None = None
            if isinstance(mapped, register.Row):
                resolved = register.owner_of(mapped, declaration.lines)
                if resolved is not None and resolved.system is not None:
                    system = resolved.system
                    if mapped.get("verdict") == "scope-in":
                        owners = register.covered_units(mapped, declaration.lines) or ()
            elif isinstance(mapped, str) and mapped:
                system = mapped
            if system is None:
                system = _module_system(relative, known)
            chain_systems: tuple[str, ...] | None = None
            if name.startswith("test_chain_"):
                chain = chains_table.get(name.removeprefix("test_chain_"))
                named = chain.get("systems") if isinstance(chain, dict) else None
                if isinstance(named, list | tuple) and named and all(isinstance(entry, str) for entry in named):
                    chain_systems = tuple(named)
            found.append(
                DeclaredTest(evidence.key, name, relative, declaration, picker, case, system, chain_systems, owners)
            )
    return found, errors


def _rows(root: Path) -> list[_Row]:
    found: list[_Row] = []
    for legacy_path, file in register.register_files(root).items():
        for row in register.read_file(file, legacy_path):
            system = row.get("system")
            found.append(
                _Row(
                    row.item.key,
                    str(row.get("verdict") or ""),
                    str(system) if system else None,
                    row,
                    tuple(register.owners(row)),
                )
            )
    return found


def _counts(report: RunReport, system: str) -> dict[str, int]:
    counts = report.systems.get(system, {})
    return {name: int(counts.get(name, 0)) for name in _COUNTS}


def _test_outcome(outcomes: Mapping[tuple[str, str], str] | None, test: DeclaredTest) -> str | None:
    if outcomes is None:
        return None
    module = test.source.removesuffix(".py")
    matched = [
        outcome
        for (classname, name), outcome in outcomes.items()
        if name == test.test
        and (classname == module or module.endswith("/" + classname) or classname.endswith("/" + module))
    ]
    if not matched:
        return None
    if all(outcome == "passed" for outcome in matched):
        return "passed"
    return next(outcome for outcome in matched if outcome != "passed")


def _part_gaps(
    tests: Iterable[DeclaredTest],
    units: Iterable[tuple[_Row, register.Owner]],
    outcomes: Mapping[tuple[str, str], str] | None,
) -> list[str]:
    problems: list[str] = []
    listed = list(tests)
    for row, owner in units:
        where = f"{row.key} lines {register.lines_text(owner.lines)}"
        matching = [test for test in listed if test.item == row.key and owner in test.owners]
        if not matching:
            problems.append(f"{where}: no comparison")
            continue
        covered = {test.case for test in matching}
        declared = {case for test in matching for case in test.declaration.cases}
        for case in sorted(declared - covered):
            problems.append(f"{where}: case {case} has no test")
        for test in matching:
            outcome = _test_outcome(outcomes, test)
            if outcome != "passed":
                detail = outcome if outcome is not None else "did not run"
                problems.append(f"{where}: {test.source}::{test.test} {detail}")
    return problems


def _chosen_cases(tests: Iterable[DeclaredTest]) -> dict[tuple[str, str], DeclaredTest]:
    """One test per (item, case), preferring a test that selects that case."""
    chosen: dict[tuple[str, str], DeclaredTest] = {}
    for test in tests:
        for case in test.declaration.cases:
            key = (test.item, case)
            if key not in chosen or (chosen[key].case != case and test.case == case):
                chosen[key] = test
    return chosen


def _read_rules(root: Path) -> tuple[rulings.Rulings | None, str | None]:
    try:
        return rulings.read(root), None
    except rulings.RulingError as error:
        return None, str(error)


def _ruled_difference(rules: rulings.Rulings, item: str, output: str, case: str) -> bool:
    for entry in rules.entries:
        if entry.kind not in ("renewal", "defect"):
            continue
        if entry.item != item or entry.output != output or case not in entry.cases:
            continue
        if entry.kind == "renewal" or entry.decision == "corrected":
            return True
    return False


def _ruled_unverified(rules: rulings.Rulings, item: str, case: str) -> bool:
    return any(entry.kind == "unverified" and entry.item == item and case in entry.cases for entry in rules.entries)


def _evidence(
    root: Path,
    tests: Iterable[DeclaredTest],
    rules: rulings.Rulings | None,
) -> tuple[int, tuple[str, ...]]:
    chosen = _chosen_cases(tests)
    statuses: dict[tuple[str, str, str], reference_values.Status] = {}
    problems: list[str] = []
    for (item, case), test in sorted(chosen.items()):
        for side in reference_values.SIDES:
            try:
                state = reference_values.status(root, test.declaration, test.picker, case, side)
            except Exception as error:
                problems.append(f"{item} {case}.{side}: cannot be checked: {type(error).__name__}: {error}")
                continue
            statuses[(item, case, side)] = state
            for problem in state.problems:
                problems.append(f"stored value {state.key}: {problem}")
    if rules is not None:
        for item, case in sorted(chosen):
            old = statuses.get((item, case, "old"))
            today = statuses.get((item, case, "today"))
            if (
                old is not None
                and old.valid
                and old.record is not None
                and old.record.unverified
                and not _ruled_unverified(rules, item, case)
            ):
                problems.append(f"{item} {case}: the old text never ran and has no ruling")
            if old is None or today is None or not old.usable or not today.usable:
                continue
            assert old.record is not None and today.record is not None
            try:
                classified = reference_values.compare_old(old.record.outputs or {}, today.record.outputs or {})
            except Exception as error:
                problems.append(f"{item} {case}: old and today cannot be compared: {type(error).__name__}: {error}")
                continue
            for output, kind in sorted(classified.items(), key=lambda pair: str(pair[0])):
                if kind == reference_values.DIFFERENT and not _ruled_difference(rules, item, output, case):
                    problems.append(f"{item} {case} output {output}: old and today differ without a ruling")
    return len(chosen) * len(reference_values.SIDES), tuple(problems)


def junit_path(root: Path) -> Path:
    """Where the corpus run writes the JUnit report beside the run report."""
    return report_path(Path(root)).with_name("junit.xml")


def _junit_outcomes(root: Path) -> tuple[dict[tuple[str, str], str] | None, str | None]:
    path = junit_path(root)
    if not path.is_file():
        return None, None
    try:
        tree = ElementTree.parse(path)
    except (OSError, ElementTree.ParseError) as error:
        return None, f"{path}: cannot be read: {error}"
    found: dict[tuple[str, str], str] = {}
    for case in tree.getroot().iter("testcase"):
        classname = str(case.get("classname") or "").replace(".", "/").strip("/")
        key = (classname, str(case.get("name") or ""))
        if case.find("failure") is not None or case.find("error") is not None:
            outcome = "failed"
        else:
            skipped = case.find("skipped")
            if skipped is None:
                outcome = "passed"
            elif "xfail" in str(skipped.get("type") or ""):
                outcome = "xfailed"
            else:
                outcome = "skipped"
        previous = found.get(key)
        if previous is None or previous == "passed":
            found[key] = outcome
    return found, None


def _junit_ran(root: Path) -> tuple[set[tuple[str, str]] | None, str | None]:
    outcomes, error = _junit_outcomes(root)
    return (None if outcomes is None else set(outcomes)), error


def _test_ran(ran: set[tuple[str, str]], test: DeclaredTest) -> bool:
    module = test.source.removesuffix(".py")
    return any(
        name == test.test
        and (classname == module or module.endswith("/" + classname) or classname.endswith("/" + module))
        for classname, name in ran
    )


def _inventory_problems(
    tests: Iterable[DeclaredTest],
    scope_rows: Iterable[_Row],
    counts: Mapping[str, int],
    ran: set[tuple[str, str]] | None = None,
) -> list[str]:
    problems: list[str] = []
    listed = list(tests)
    rows = list(scope_rows)
    for test in listed:
        if not test.test.startswith("test"):
            problems.append(f"{test.source}::{test.test}: declared test is not collected by pytest")
        elif ran is not None and not _test_ran(ran, test):
            problems.append(f"{test.source}::{test.test}: declared test did not run")
    for row in rows:
        if not any(test.item == row.key for test in listed):
            problems.append(f"{row.key}: no corpus test cites this scope-in row")
    expected: set[tuple[str, str]] = set()
    covered: set[tuple[str, str]] = set()
    declared = 0
    for row in rows:
        for test in listed:
            if test.item != row.key:
                continue
            declared += 1
            expected.update((row.key, case) for case in test.declaration.cases)
            covered.add((test.item, test.case))
    for item, case in sorted(expected - covered):
        problems.append(f"{item} case {case}: no corpus test runs it")
    green = int(counts.get("passed", 0)) + int(counts.get("retrofit", 0))
    if green < declared:
        problems.append(f"{declared - green} declared corpus test(s) did not run")
    for name in ("waiting", "skipped", "failed", "VOID"):
        count = int(counts.get(name, 0))
        if count:
            problems.append(f"{count} {name} test(s)")
    return problems


def _summary(outcome: SystemOutcome) -> str:
    counts = outcome.counts
    state = "released" if outcome.complete else "not released"
    return (
        f"{outcome.name} ({state}): waiting={counts['waiting']} evidence={len(outcome.evidence)} "
        f"passed={counts['passed']} retrofit={counts['retrofit']} skipped={counts['skipped']} "
        f"failed={counts['failed']} VOID={counts['VOID']} stored={outcome.stored}"
    )


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", text, re.IGNORECASE) is not None


def _history_problems(root: Path, tag: str, systems: Iterable[str]) -> list[str]:
    path = root / _HISTORY
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        return [f"{_HISTORY}: cannot be read: {error}"]
    lines = text.splitlines()
    selected: tuple[int, int] | None = None
    version = tag[1:] if tag[:1] in ("v", "V") else tag
    token = re.compile(rf"(?<![A-Za-z0-9._-])[vV]?{re.escape(version)}(?![A-Za-z0-9._-])")
    for index, line in enumerate(lines):
        match = re.match(r"^(#{1,6})\s+(.*)$", line)
        if match is None:
            continue
        title = match.group(2)
        if token.search(title) is None:
            continue
        level = len(match.group(1))
        end = len(lines)
        for later in range(index + 1, len(lines)):
            next_heading = re.match(r"^(#{1,6})\s+", lines[later])
            if next_heading is not None and len(next_heading.group(1)) <= level:
                end = later
                break
        selected = (index + 1, end)
        break
    if selected is None:
        return [f"{_HISTORY}: no section for version {tag}"]
    section = "\n".join(lines[selected[0] : selected[1]])
    problems: list[str] = []
    for name in systems:
        if not _mentions(section, name):
            problems.append(f"{_HISTORY}: version {tag} does not name unreleased system {name}")
    return problems


def _doc_files(root: Path) -> list[Path]:
    found: list[Path] = []
    readme = root / _DOC_FILE
    if readme.is_file():
        found.append(readme)
    folder = root / _DOC_FOLDER
    if folder.is_dir():
        found.extend(sorted(folder.rglob("*.md")))
    return found


def _passage_reader() -> Any:
    """The one reader of the marks of passages, of the checkout this module is run from."""
    path = Path(__file__).resolve().parents[3] / _PASSAGES
    return reference_values.load_module_file(path, prefix="_release_check")


def _docs_problems(
    root: Path, unreleased: Sequence[str], systems: Sequence[str], *, trial: bool
) -> tuple[list[str], list[str]]:
    """Wrong marks in the user documentation and what the README says about unreleased systems."""
    passages = _passage_reader()
    stops: list[str] = []
    reports: list[str] = []
    for path in _doc_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            stops.append(f"{relative}: cannot be read: {error}")
            continue
        readme = relative == _DOC_FILE
        found, wrong = passages.read(relative, text, systems)
        # A mark that is absent or wrong hides what its passage is about.
        (reports if trial else stops).extend(wrong)
        if not readme:
            continue
        for passage in found:
            for name in unreleased:
                if name == passage.system or name in passage.needs:
                    verb = "describes" if name == passage.system else "needs"
                    stops.append(
                        f"{relative}:{passage.line}: passage `{passage.name}`: "
                        f"user documentation {verb} unreleased system {name}"
                    )
        lines = passages.without_marks(text).splitlines()
        for name in unreleased:
            for number, line in enumerate(lines, 1):
                if _mentions(line, name):
                    stops.append(f"{relative}:{number}: user documentation describes unreleased system {name}")
                    break
    return stops, reports


def decide(root: Path, report: RunReport, *, tag: str | None = None) -> Decision:
    """Decide the release from the run report and the evidence in the repository at ``root``."""
    root = Path(root)
    stops: list[str] = []
    reports: list[str] = []
    mismatch_texts = [str(item) for item in report.environment.get("mismatches", [])]
    if int(report.environment.get("VOID", 0)) or mismatch_texts:
        detail = "; ".join(mismatch_texts) if mismatch_texts else "the environment does not match its lock and settings"
        return Decision(stops=(f"wrong environment: {detail}",))
    systems = register.system_records(root)
    outcomes: list[SystemOutcome] = []
    try:
        rows = _rows(root)
    except (CorpusError, OSError) as error:
        stops.append(f"register: {error}")
        rows = []
    row_map: dict[str, register.Row] = {}
    for row in rows:
        if row.row is not None and row.key not in row_map:
            row_map[row.key] = row.row
    known = {system.name for system in systems}
    released = {system.name for system in systems if system.complete}
    tests, discovery_errors = _declared_tests(root, known, row_map)
    stops.extend(discovery_errors)
    outcomes_by_test, junit_error = _junit_outcomes(root)
    if junit_error is not None:
        stops.append(f"test report: {junit_error}")
    ran = None if outcomes_by_test is None else set(outcomes_by_test)
    rules, ruling_error = _read_rules(root)
    if ruling_error is not None:
        stops.append(f"rulings: {ruling_error}")
    unreleased: list[str] = []
    for system in systems:
        counts = _counts(report, system.name)
        selected = [
            test
            for test in tests
            if test.system == system.name and (test.chain_systems is None or set(test.chain_systems) <= released)
        ]
        stored, evidence = _evidence(root, selected, rules)
        outcome = SystemOutcome(system.name, system.complete, counts, stored, evidence)
        outcomes.append(outcome)
        reports.append(_summary(outcome))
        plain_rows = [row for row in rows if row.verdict == "scope-in" and row.system == system.name and not row.parts]
        part_units = [
            (row, owner)
            for row in rows
            if row.verdict == "scope-in" and row.parts
            for owner in row.owners
            if owner.system == system.name
        ]
        gaps = _part_gaps(selected, part_units, outcomes_by_test)
        if system.complete:
            for problem in _inventory_problems(selected, plain_rows, counts, ran):
                stops.append(f"{system.name}: {problem}")
            for problem in gaps:
                stops.append(f"{system.name}: {problem}")
            for problem in evidence:
                stops.append(f"{system.name}: {problem}")
        else:
            unreleased.append(system.name)
            reports.extend(f"{system.name}: {problem}" for problem in evidence)
            reports.extend(f"{system.name}: {problem}" for problem in gaps)
    if tag is not None and unreleased:
        stops.extend(_history_problems(root, tag, unreleased))
        trial = _TRIAL_TAG.search(tag) is not None
        held, told = _docs_problems(root, unreleased, [system.name for system in systems], trial=trial)
        stops.extend(held)
        reports.extend(told)
    return Decision(tuple(stops), tuple(reports), tuple(outcomes))


def run_corpus(root: Path) -> None:
    """Run the corpus in the locked test environment, replacing any earlier report."""
    report_path(Path(root)).unlink(missing_ok=True)
    junit = junit_path(Path(root))
    junit.unlink(missing_ok=True)
    environment.run("test", ["-m", "pytest", CORPUS, "-q", f"--junitxml={junit}"], cwd=root)


def planning_main(root: Path, planning: Path, *, write: bool) -> int:
    try:
        systems = register.system_records(root)
        if not planning.is_dir():
            print(f"error: planning directory {planning} does not exist", file=sys.stderr)
            return 1
        listed = {system.name for system in systems}
        missing = [system.name for system in systems if not (planning / system.name / "records").is_dir()]
        extra = sorted(
            path.name
            for path in planning.iterdir()
            if path.is_dir() and (path / "records").is_dir() and path.name not in listed
        )
        if missing:
            print(
                f"error: planning directory {planning} has no records folder for system(s): {', '.join(missing)}",
                file=sys.stderr,
            )
        if extra:
            print(
                f"error: planning directory {planning} has a records folder for system(s) not listed "
                f"in systems.toml: {', '.join(extra)}",
                file=sys.stderr,
            )
        if missing or extra:
            return 1
        wanted = {system.name: planning_complete(planning, system.name) for system in systems}
    except (CorpusError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    differences = [
        (system.name, system.complete, wanted[system.name])
        for system in systems
        if system.complete != wanted[system.name]
    ]
    for name, old, new in differences:
        print(f"{name}: complete is {old}, the planning records say {new}")
    if differences and write:
        try:
            path = register.write_complete(root, wanted)
        except (CorpusError, OSError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(f"wrote {path}")
        return 0
    return 1 if differences else 0


def release_main(root: Path, tag: str | None) -> int:
    try:
        run_corpus(root)
    except Exception as error:
        print(f"error: the corpus could not be run: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    path = report_path(root)
    if not path.is_file():
        print(f"error: the corpus run wrote no report at {path}", file=sys.stderr)
        return 1
    try:
        report = RunReport.read(path)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    try:
        decision = decide(root, report, tag=tag)
    except (CorpusError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for line in decision.reports:
        print(line)
    for stop in decision.stops:
        print(f"stop: {stop}")
    if decision.stops:
        print(f"release stopped: {len(decision.stops)} problem(s)")
        return 1
    print("release check passed")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.equivalence.release_check",
        description="Decide a release from the released systems' corpus tests and evidence.",
    )
    parser.add_argument("--root", default=".", help="the repository root")
    parser.add_argument(
        "--planning", metavar="DIR", help="compare the complete fields with the planning records under DIR"
    )
    parser.add_argument(
        "--write", action="store_true", help="write the complete fields into systems.toml (with --planning)"
    )
    parser.add_argument("--tag", metavar="TAG", help="check HISTORY.md and user documentation for this version")
    parsed = parser.parse_args(argv)
    if parsed.write and parsed.planning is None:
        parser.error("--write needs --planning")
    root = Path(parsed.root).resolve()
    if parsed.planning is not None:
        return planning_main(root, Path(parsed.planning), write=parsed.write)
    return release_main(root, parsed.tag)


if __name__ == "__main__":
    sys.exit(main())
