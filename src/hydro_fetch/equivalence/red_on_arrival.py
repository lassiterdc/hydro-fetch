"""Find new code through the tables, compute the waiting mark, and write the run report.

Each system has a table at ``tests/equivalence/new_code/{system}.py`` (DR-10). An entry names one
legacy item and is a function from the built inputs of one case to the named outputs::

    from hydro_fetch.equivalence.red_on_arrival import entry

    @entry("<item key>")
    def compute(inputs):
        return {"y": inputs["x"] + 1}

``retrofit=True`` marks code that existed before its test. A test whose item has no entry gets the
strict expected-failure mark :func:`waiting_mark`, which accepts only ``NotRegisteredError``, so one
entry leaves the other items waiting. A table that does not import, a double entry, or an entry
for an unknown item or another system raises :class:`TableError`, never waits.

Before any corpus test, the running interpreter is compared with the environment's lock and
settings (DR-1): :func:`environment_void` names each difference, and :func:`calculation_settings`
applies the recorded calculation settings, reads them back and restores the earlier ones, raising
VOID when they do not read back. A :class:`RunReport` counts passed, waiting, retrofit, skipped,
VOID, failed and accepted corrections for each system.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence import environment, register
from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence.corpus_record import Item, parse_key, read_manifest
from hydro_fetch.equivalence.lift_runner import Declaration

ROOT = environment.ROOT
NEW_CODE = "tests/equivalence/new_code"
CHAIN_TABLE = "chains"
ENTRIES_ATTRIBUTE = "__new_code_entries__"
CHAIN_ENTRIES_ATTRIBUTE = "__chain_code_entries__"
OUTCOMES = ("passed", "waiting", "retrofit", "skipped", "VOID", "failed")
COUNT_FIELDS = (*OUTCOMES, "accepted_corrections")
_MISSING = object()


class TableError(ValueError):
    """A table of new code that cannot be read, repeats an item, or names the wrong system."""


@dataclass(frozen=True)
class Entry:
    """One table entry: the new side of one legacy item's lines, and whether it is retrofitted code."""

    item: str
    function: Callable[[Any], Mapping[str, Any]]
    retrofit: bool = False
    lines: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class Table:
    """The entries of one system's table, keyed by legacy item and the lines the entry covers."""

    system: str
    path: Path
    entries: Mapping[tuple[str, tuple[tuple[int, int], ...]], Entry]

    def __contains__(self, item: object) -> bool:
        if isinstance(item, tuple) and len(item) == 2:
            key = (str(item[0]), register.line_ranges(item[1]))
        else:
            key = (str(item), ())
        return key in self.entries

    def get(self, item: str, lines: Iterable[Iterable[int]] | None = ()) -> Entry | None:
        try:
            chosen = register.line_ranges(lines)
        except ValueError:
            return None
        return self.entries.get((item, chosen))


def entry(
    item: str,
    *,
    retrofit: bool = False,
    lines: Iterable[Iterable[int]] | None = (),
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a function as one item's new side in ``tests/equivalence/new_code/{system}.py``.

    The function takes the built inputs of one case and returns a mapping of named outputs.
    ``retrofit=True`` marks code that existed before its test. ``lines`` names the ranges of lines
    the entry covers; empty means the lines the register row keeps for itself. The entry is recorded
    in the module that calls :func:`entry`, which is the table, even when the function was defined or
    wrapped in another module.
    """
    if not isinstance(item, str) or not item:
        raise TableError("a table entry must name a legacy item")
    if not isinstance(retrofit, bool):
        raise TableError(f"the entry for {item} must say retrofit true or false")
    try:
        chosen_lines = register.line_ranges(lines)
    except ValueError as error:
        raise TableError(f"the entry for {item}: {error}") from error
    caller = sys._getframe(1).f_globals

    def register_function(function: Callable[..., Any]) -> Callable[..., Any]:
        if not inspect.isfunction(function):
            raise TableError(f"the entry for {item} must decorate a Python function")
        recorded = caller.setdefault(ENTRIES_ATTRIBUTE, [])
        if not isinstance(recorded, list):
            raise TableError(f"the entry for {item}: {ENTRIES_ATTRIBUTE} is not a list")
        recorded.append((item, function, retrofit, chosen_lines))
        return function

    return register_function


def chain_entry(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a function as one chain's new side in ``tests/equivalence/new_code/chains.py``.

    The function takes the built inputs of the chain's case and returns a mapping of named
    outputs. The entry is recorded in the module that calls :func:`chain_entry`, which is the
    chain table, even when the function was defined or wrapped in another module.
    """
    if not isinstance(name, str) or not name:
        raise TableError("a chain table entry must name a chain")
    caller = sys._getframe(1).f_globals

    def register_function(function: Callable[..., Any]) -> Callable[..., Any]:
        if not inspect.isfunction(function):
            raise TableError(f"the chain entry for {name} must decorate a Python function")
        recorded = caller.setdefault(CHAIN_ENTRIES_ATTRIBUTE, [])
        if not isinstance(recorded, list):
            raise TableError(f"the chain entry for {name}: {CHAIN_ENTRIES_ATTRIBUTE} is not a list")
        recorded.append((name, function))
        return function

    return register_function


def item_rows(root: Path) -> dict[str, register.Row]:
    """Every register row, keyed by its item key."""
    found: dict[str, register.Row] = {}
    for legacy_path, file in register.register_files(root).items():
        for row in register.read_file(file, legacy_path):
            found[row.item.key] = row
    return found


def _row_systems(root: Path) -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    for key, row in item_rows(root).items():
        system = row.get("system")
        found[key] = str(system) if system else None
    return found


def registered_systems(root: Path) -> set[str]:
    """Every system name recorded in ``tests/equivalence/register/systems.toml``."""
    return set(register.systems(Path(root)))


def systems_by_item(root: Path) -> dict[str, str]:
    """Every register row's item key to the system of the row itself, leaving out rows with none."""
    return {item: system for item, system in _row_systems(Path(root)).items() if system is not None}


def _load_module(path: Path) -> Any:
    from hydro_fetch.equivalence import reference_values

    try:
        return reference_values.load_module_file(path, prefix="_new_code")
    except reference_values.ReferenceValueError as error:
        raise TableError(f"{path}: the table does not import: {error}") from error
    except Exception as error:
        raise TableError(f"{path}: the table does not import: {type(error).__name__}: {error}") from error


def read_table(root: Path, system: str) -> Table:
    """The table of new code for one system; a missing file is an empty table.

    A table that does not import, a double entry, or an entry for an item that the manifest does
    not hold, or for lines that belong to no system or to another system, raises
    :class:`TableError`.
    """
    root = Path(root)
    path = root / NEW_CODE / f"{system}.py"
    if not path.is_file():
        return Table(system, path, {})
    files = read_manifest(root)["files"]
    known = {f"{name}:{first}-{last}" for name, info in files.items() for first, last in info["items"]}
    rows = item_rows(root)
    module = _load_module(path)
    recorded = vars(module).get(ENTRIES_ATTRIBUTE, [])
    if not isinstance(recorded, list):
        raise TableError(f"{path}: {ENTRIES_ATTRIBUTE} must be a list")
    entries: dict[tuple[str, tuple[tuple[int, int], ...]], Entry] = {}
    for raw in recorded:
        if not (isinstance(raw, tuple) and len(raw) == 4):
            raise TableError(f"{path}: an entry must be (item, function, retrofit, lines)")
        item, function, retrofit, given = raw
        if not isinstance(item, str) or not callable(function) or not isinstance(retrofit, bool):
            raise TableError(f"{path}: an entry must be (item, function, retrofit, lines)")
        try:
            chosen = register.line_ranges(given)
        except ValueError as error:
            raise TableError(f"{path}: {item}: {error}") from error
        key = (item, chosen)
        if key in entries:
            where = f" lines {register.lines_text(chosen)}" if chosen else ""
            raise TableError(f"{path}: double entry for {item}{where}")
        if item not in known:
            raise TableError(f"{path}: {item} is not an item of the manifest")
        row = rows.get(item, _MISSING)
        if row is _MISSING:
            raise TableError(f"{path}: {item} has no register row")
        owner = register.owner_of(row, chosen)
        if owner is None:
            where = f" lines {register.lines_text(chosen)}" if chosen else ""
            raise TableError(f"{path}: {item}{where} do not belong to one system")
        if owner.system is None:
            raise TableError(f"{path}: {item} belongs to no system, not {system!r}")
        if owner.system != system:
            raise TableError(f"{path}: {item} belongs to system {owner.system!r}, not {system!r}")
        entries[key] = Entry(item, function, retrofit, chosen)
    return Table(system, path, entries)


def find(
    root: Path,
    item: str,
    system: str | None = None,
    lines: Iterable[Iterable[int]] | None = (),
) -> Entry | None:
    """The entry registering new code for one legacy item's lines, or None when its table has none."""
    root = Path(root)
    chosen = system
    if chosen is None:
        row = item_rows(root).get(item)
        if row is None:
            raise TableError(f"{item}: no register row names its system")
        owner = register.owner_of(row, lines)
        if owner is None or owner.system is None:
            raise TableError(f"{item}: no register row names its system")
        chosen = owner.system
    return read_table(root, chosen).get(item, lines)


def registered(root: Path, item: str | Item, lines: Iterable[Iterable[int]] | None = ()) -> bool:
    """True when the item's table has an entry for these lines; the one registration reader (DR-10).

    ``licence.new_code_registered`` scans table text for a quoted key, so a comment can register
    a missing item and a key built from a constant can be missed. The corpus harness gives the
    equivalence decorator this reader so the wait mark and the run agree.
    """
    key = item if isinstance(item, str) else item.key
    return find(Path(root), key, lines=lines) is not None


def check_tables(root: Path, systems: Iterable[str] | None = None) -> None:
    """Refuse a Python file under ``tests/equivalence/new_code`` whose name is not a system.

    A table file must sit directly under ``tests/equivalence/new_code`` and is named for a
    registered system, or ``chains.py`` for the chains' own table; no table reader loads a file
    that fails either rule, so an entry in it would otherwise wait silently.
    """
    folder = Path(root) / NEW_CODE
    if not folder.is_dir():
        return
    known = registered_systems(root) if systems is None else set(systems)
    for path in sorted(folder.rglob("*.py")):
        if path.parent != folder:
            raise TableError(f"{path}: a table must sit directly under {NEW_CODE}, not in a subfolder")
        if path.name == "__init__.py":
            continue
        if path.stem == CHAIN_TABLE or path.stem in known:
            continue
        raise TableError(f"{path}: {path.stem!r} is not a registered system")


def new_side(
    item: str,
    root: Path | None = None,
    system: str | None = None,
    lines: Iterable[Iterable[int]] | None = (),
) -> Callable[[Any], Mapping[str, Any]]:
    """A function the equivalence decorator can take as its ``new`` side for one legacy item's lines.

    The lookup happens when the new side runs, through the table of the system that owns the lines.
    A missing entry raises :class:`NotRegisteredError`, so the test can wait.
    """
    base = ROOT if root is None else Path(root)

    def run(inputs: Any) -> Mapping[str, Any]:
        found = find(base, item, system, lines)
        if found is None:
            raise report.NotRegisteredError(
                report.Blame("NEW-WRONG", f"no table entry registers new code for {item}", party="new code")
            )
        outputs = found.function(inputs)
        if not isinstance(outputs, Mapping):
            raise TypeError(f"the table entry for {item} must return a mapping of named outputs")
        return dict(outputs)

    return run


def item_of(test: Callable[..., Any] | None) -> str | None:
    """The legacy item key a test decorated by ``equivalence`` carries, or None.

    The decorator keeps its ``Evidence`` in the wrapper's closure; a test that carries no
    evidence, or a key that ``parse_key`` refuses, belongs to no legacy item.
    """
    seen: set[int] = set()
    current: Any = test
    while callable(current) and id(current) not in seen:
        seen.add(id(current))
        function = getattr(current, "__func__", current)
        try:
            closure = inspect.getclosurevars(function)
        except (TypeError, ValueError):
            closure = None
        if closure is not None:
            evidence = closure.nonlocals.get("evidence")
            key = getattr(evidence, "key", None)
            if isinstance(key, str) and key:
                try:
                    parse_key(key)
                except ValueError:
                    pass
                else:
                    return key
        current = getattr(current, "__wrapped__", None)
    return None


def lines_of(test: Callable[..., Any] | None) -> tuple[tuple[int, int], ...] | None:
    """The lines of the declaration a test decorated by ``equivalence`` carries, or None."""
    seen: set[int] = set()
    current: Any = test
    while callable(current) and id(current) not in seen:
        seen.add(id(current))
        function = getattr(current, "__func__", current)
        try:
            closure = inspect.getclosurevars(function)
        except (TypeError, ValueError):
            closure = None
        if closure is not None:
            declaration = closure.nonlocals.get("declaration")
            if isinstance(declaration, Declaration):
                return declaration.lines
        current = getattr(current, "__wrapped__", None)
    return None


def waiting_reason(item: str, lines: Iterable[Iterable[int]] | None = ()) -> str:
    """The reason of the expected-failure mark an item without a table entry carries."""
    chosen = register.line_ranges(lines)
    if not chosen:
        return f"no registered new code for {item}"
    return f"no registered new code for {item} lines {register.lines_text(chosen)}"


def waiting_mark(item: str, lines: Iterable[Iterable[int]] | None = ()) -> Any:
    """The strict expected-failure mark for an item whose table has no entry.

    It accepts only :class:`NotRegisteredError`; another failure or a pass fails the run.
    """
    import pytest

    return pytest.mark.xfail(reason=waiting_reason(item, lines), strict=True, raises=report.NotRegisteredError)


def environment_void(mismatches: Iterable[environment.Mismatch | str]) -> str:
    """The VOID cause that names every difference between the running environment and its lock."""
    differences = [item if isinstance(item, str) else str(item) for item in mismatches]
    detail = "; ".join(differences) if differences else "the lock and settings do not match"
    return f"the environment does not match its lock and settings: {detail}"


@contextlib.contextmanager
def calculation_settings(name: str | None = None) -> Iterator[None]:
    """Apply the calculation settings, read them back, and restore the earlier ones.

    A setting that does not read back raises VOID; an error in the body is left as it was.
    """
    from hydro_fetch.equivalence import reference_values

    chosen = environment.current_name() if name is None else name
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(reference_values._calculation_settings(chosen))
        except report.EquivalenceError:
            raise
        except Exception as error:
            cause = f"the calculation settings did not read back: {type(error).__name__}: {error}"
            raise report.VoidError(report.void(cause)) from error
        yield


def report_path(root: Path) -> Path:
    """Where the run report of the repository at ``root`` is written."""
    return Path(root) / ".equivalence" / "report.json"


def _zero_counts() -> dict[str, int]:
    return dict.fromkeys(COUNT_FIELDS, 0)


@dataclass
class RunReport:
    """Outcome counts per system, plus what the environment check found.

    A passing test whose table entry is marked ``retrofit=True`` counts under ``retrofit``; every
    other passing test counts under ``passed``, so the two are counted apart. ``accepted_corrections``
    counts accepted corrected outputs, which may be more than one per passing test. ``environment``
    holds the differences that replaced the corpus tests with one VOID item, and ``VOID`` 1 when
    that happened.
    """

    systems: dict[str, dict[str, int]] = field(default_factory=dict)
    environment: dict[str, Any] = field(default_factory=lambda: {"mismatches": [], "VOID": 0})

    @classmethod
    def empty(cls, systems: Iterable[str]) -> RunReport:
        """A report with every named system at zero."""
        found = cls()
        for system in systems:
            found.systems[str(system)] = _zero_counts()
        return found

    def record(self, system: str, outcome: str) -> None:
        """Count one test outcome for one system."""
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}; choose one of {', '.join(OUTCOMES)}")
        counts = self.systems.setdefault(system, _zero_counts())
        counts[outcome] += 1

    def record_correction(self, system: str) -> None:
        """Count one accepted correction for one system."""
        counts = self.systems.setdefault(system, _zero_counts())
        counts["accepted_corrections"] += 1

    def record_environment_void(self, mismatches: Iterable[environment.Mismatch | str]) -> None:
        """Note the environment differences that replaced the corpus tests with one VOID item."""
        texts = [item if isinstance(item, str) else str(item) for item in mismatches]
        self.environment = {"mismatches": texts, "VOID": 1}

    def to_dict(self) -> dict[str, Any]:
        """The JSON-ready form of the report."""
        return {
            "systems": {
                system: {name: int(counts.get(name, 0)) for name in COUNT_FIELDS}
                for system, counts in sorted(self.systems.items())
            },
            "environment": {
                "mismatches": [str(text) for text in self.environment.get("mismatches", [])],
                "VOID": int(self.environment.get("VOID", 0)),
            },
        }

    def write(self, path: Path) -> None:
        """Write the report to ``path`` as JSON."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> RunReport:
        """Read a report written by :meth:`write`."""
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"{path}: cannot be read as a run report: {error}") from error
        if not isinstance(data, dict) or not isinstance(data.get("systems"), dict):
            raise ValueError(f"{path}: not a run report")
        found = cls()
        for system, counts in data["systems"].items():
            if not isinstance(counts, dict):
                raise ValueError(f"{path}: the counts of {system!r} must be a table")
            found.systems[str(system)] = {name: int(counts.get(name, 0)) for name in COUNT_FIELDS}
        environment = data.get("environment", {})
        mismatches: Sequence[Any] = environment.get("mismatches", []) if isinstance(environment, dict) else []
        found.environment = {
            "mismatches": [str(text) for text in mismatches] if isinstance(mismatches, list) else [],
            "VOID": int(environment.get("VOID", 0)) if isinstance(environment, dict) else 0,
        }
        return found
