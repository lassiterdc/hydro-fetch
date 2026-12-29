# Ported from multidriver-swg tests/correspondence/compare.py at commit e585beefc8,
# licensed AGPL-3.0-or-later (see LICENSE).
"""The two licences a comparison reads, the records that derive a tolerance, and the measurement.

``Exact()`` is the default: every compared number must equal its reference. ``Tolerance()`` is the
only other licence a test states, and it carries no number. The number comes from the record of
that one named output in ``tests/equivalence/licences/{system}.toml``: item, output, step, reason
the step rounds differently, who confirmed it and when, library, both versions, lock digest, cases
with digests, measured difference and 64-bit difference. The allowed amount is ten times the
measured difference, in the output's own unit.

A record gives VOID -- it does not hold -- when a field is empty, the lock differs, the step is not
among the measured calls or is elementwise, the item has any unknown call, or a case or its digest
differs from the record. An ``Exact()`` output is never blocked by these checks. The confirming
person checks that the output comes from the named step; the program cannot.

``measure`` moves one library to a neighbouring version while settings, chunks and all other
packages stay fixed. Coordinates, missing values, dtype and text must be identical, or it gives no
tolerance; no difference means ``Exact()``. The first measurement is refused when new code is
already registered for the item, because a tolerance is measured before anyone sees the new
result. A difference that grew past the recorded one is refused without a ``tolerance`` ruling.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from hydro_fetch.equivalence import environment, lift_runner, operation_class, register, rulings
from hydro_fetch.equivalence.corpus_record import RECORDS, Item, parse_key
from hydro_fetch.equivalence.lift_runner import Case, Declaration

LICENCES = f"{RECORDS}/licences"
NEW_CODE = f"{RECORDS}/new_code"
FIELDS = (
    "item",
    "output",
    "step",
    "reason",
    "confirmed_by",
    "confirmed_at",
    "library",
    "from_version",
    "to_version",
    "lock_digest",
    "cases",
    "measured_difference",
    "difference_64bit",
)
_TABLE = "licence"
_TEXT_FIELDS = (
    "item",
    "output",
    "step",
    "reason",
    "confirmed_by",
    "library",
    "from_version",
    "to_version",
    "lock_digest",
)


class LicenceError(ValueError):
    """A licence record that cannot be read or written, or a measurement that is refused."""


class Exact:
    """The licence of identity: every compared number must equal its reference."""

    def admits(self, reference: np.ndarray, value: np.ndarray) -> bool:
        """True when every compared number equals its reference."""
        return bool((reference == value).all())


class Tolerance:
    """The licence of closeness: a number may differ by ``atol + rtol * abs(reference)``.

    A test states ``Tolerance()`` with no number; :func:`resolve` builds the one the record
    derives, ``Tolerance(atol=ten times the measured difference)``. Arguments are still accepted so
    the comparison policy can be exercised directly.
    """

    def __init__(self, rtol: float = 0.0, atol: float = 0.0) -> None:
        if rtol < 0 or atol < 0:
            raise ValueError(f"a tolerance cannot be negative: rtol={rtol!r}, atol={atol!r}")
        self.rtol, self.atol = rtol, atol

    def admits(self, reference: np.ndarray, value: np.ndarray) -> bool:
        """True when every compared number is within ``atol + rtol * abs(reference)``.

        An integer of magnitude 2**53 or more is checked in Python integer arithmetic, because a
        float check rounds it and would let a value one unit off pass even at zero tolerance. An
        infinity matches the same infinity and nothing else.
        """
        if reference.dtype.kind in "iu":
            limit = 2**53
            if ((reference >= limit) | (reference <= -limit) | (value >= limit) | (value <= -limit)).any():
                return all(
                    abs(int(seen) - int(wanted)) <= Fraction(self.atol) + Fraction(self.rtol) * abs(int(wanted))
                    for wanted, seen in zip(reference.flat, value.flat, strict=True)
                )
            reference = reference.astype("f8")
            value = value.astype("f8")
        with np.errstate(over="ignore", invalid="ignore"):
            allowed = self.atol + self.rtol * np.abs(reference)
            difference = np.abs(value - reference)
        infinite = np.isinf(reference) | np.isinf(value)
        close = np.where(infinite, value == reference, difference <= allowed)
        return bool(close.all())

    def __repr__(self) -> str:
        return f"Tolerance(rtol={self.rtol!r}, atol={self.atol!r})"


@dataclass(frozen=True)
class CaseDigest:
    """One case the record was measured on, and the digest that pins its values and builder."""

    case: str
    digest: str


@dataclass(frozen=True)
class Record:
    """One derivation record of a tolerance, keyed by its legacy item and named output."""

    item: str
    output: str
    step: str
    reason: str
    confirmed_by: str
    confirmed_at: datetime.date | None
    library: str
    from_version: str
    to_version: str
    lock_digest: str
    cases: tuple[CaseDigest, ...]
    measured_difference: float | None
    difference_64bit: float | None

    @property
    def allowed(self) -> float:
        """The allowed amount: ten times the measured difference."""
        return 10.0 * (self.measured_difference or 0.0)

    def empty_fields(self) -> tuple[str, ...]:
        """Names of the fields that are blank or absent; a record with any of them does not hold."""
        empty = [name for name in _TEXT_FIELDS if not getattr(self, name).strip()]
        if self.confirmed_at is None:
            empty.append("confirmed_at")
        if not self.cases:
            empty.append("cases")
        else:
            for index, entry in enumerate(self.cases):
                if not entry.case.strip():
                    empty.append(f"cases[{index}].case")
                if not entry.digest.strip():
                    empty.append(f"cases[{index}].digest")
        if self.measured_difference is None:
            empty.append("measured_difference")
        if self.difference_64bit is None:
            empty.append("difference_64bit")
        return tuple(empty)


@dataclass(frozen=True)
class Resolution:
    """The licence of each declared output, and the cause of every tolerance that does not hold."""

    licences: Mapping[str, Exact | Tolerance]
    voids: tuple[tuple[str, str], ...]

    @property
    def holds(self) -> bool:
        """True when every declared tolerance resolved."""
        return not self.voids

    @property
    def cause(self) -> str | None:
        """Every void as one cause line, or None."""
        if not self.voids:
            return None
        return "; ".join(f"output {output}: {cause}" for output, cause in self.voids)


@dataclass(frozen=True)
class Measured:
    """What measuring one output between the locked and the neighbouring library gave.

    ``structural`` names the cause that refuses a tolerance: a non-numeric difference between the
    runs, or a rounding cause the program cannot accept (an unknown call, a step not among the
    measured calls or an elementwise one). ``record`` is the derivation record derived when the
    output differs in numbers only and the cause is accepted. A numeric difference of zero gives
    neither a record nor a refusal: the output is Exact.
    """

    output: str
    difference: float | None
    difference_64bit: float | None
    structural: str | None
    record: Record | None


class _AnyNumbers:
    """A licence admitting every compared number, to separate numeric differences from structural ones."""

    def admits(self, reference: Any, value: Any) -> bool:
        return True


# ---- system, paths and the register ----


def licence_path(root: Path, system: str) -> Path:
    """The licence records of one system: ``tests/equivalence/licences/{system}.toml``."""
    if not isinstance(system, str) or not system or any(sep in system for sep in ("/", "\\", ".")):
        raise LicenceError(f"invalid system name {system!r}")
    return root / LICENCES / f"{system}.toml"


def system_of(root: Path, item: str | Item) -> str:
    """The system of one legacy item, read from its row in the verdict register."""
    wanted = (_item(item)).key
    for legacy_path, file in register.register_files(root).items():
        for row in register.read_file(file, legacy_path):
            if row.item.key == wanted:
                system = row.get("system")
                if not system:
                    raise LicenceError(f"{wanted}: the register row names no system")
                return str(system)
    raise LicenceError(f"{wanted}: no register row names its system")


def _item(item: str | Item) -> Item:
    if isinstance(item, Item):
        return item
    try:
        return parse_key(item)
    except ValueError as error:
        raise LicenceError(str(error)) from error


def new_code_registered(root: Path, item: str | Item) -> bool:
    """True when a table under ``tests/equivalence/new_code/`` names the item (DR-10)."""
    folder = root / NEW_CODE
    if not folder.is_dir():
        return False
    key = _item(item).key
    for path in sorted(folder.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if f'"{key}"' in text or f"'{key}'" in text:
            return True
    return False


# ---- reading and writing the records ----


def _record(sorted_file: Path, number: int, raw: object) -> Record:
    where = f"{sorted_file}: record {number}"
    if not isinstance(raw, dict):
        raise LicenceError(f"{where}: must be a table")
    if unknown := sorted(set(raw) - set(FIELDS)):
        raise LicenceError(f"{where}: unknown fields: {', '.join(str(name) for name in unknown)}")
    text: dict[str, str] = {}
    for name in FIELDS:
        if name in ("confirmed_at", "cases", "measured_difference", "difference_64bit"):
            continue
        value = raw.get(name, "")
        if not isinstance(value, str):
            raise LicenceError(f"{where}: {name} must be text")
        text[name] = value
    confirmed_at = raw.get("confirmed_at")
    if confirmed_at is not None and (
        not isinstance(confirmed_at, datetime.date) or isinstance(confirmed_at, datetime.datetime)
    ):
        raise LicenceError(f"{where}: confirmed_at must be a TOML date (YYYY-MM-DD)")
    cases_raw = raw.get("cases", [])
    if not isinstance(cases_raw, list):
        raise LicenceError(f"{where}: cases must be a list")
    cases: list[CaseDigest] = []
    for entry in cases_raw:
        if not isinstance(entry, dict):
            raise LicenceError(f"{where}: every case must be a table with case and digest")
        if unknown := sorted(set(entry) - {"case", "digest"}):
            raise LicenceError(f"{where}: unknown case fields: {', '.join(str(name) for name in unknown)}")
        case, digest = entry.get("case", ""), entry.get("digest", "")
        if not isinstance(case, str) or not isinstance(digest, str):
            raise LicenceError(f"{where}: a case's name and digest must be text")
        cases.append(CaseDigest(case, digest))
    numbers: dict[str, float | None] = {}
    for name in ("measured_difference", "difference_64bit"):
        value = raw.get(name)
        if value is None:
            numbers[name] = None
        elif isinstance(value, bool) or not isinstance(value, int | float):
            raise LicenceError(f"{where}: {name} must be a number")
        else:
            numbers[name] = float(value)
    return Record(
        item=text["item"],
        output=text["output"],
        step=text["step"],
        reason=text["reason"],
        confirmed_by=text["confirmed_by"],
        confirmed_at=confirmed_at,
        library=text["library"],
        from_version=text["from_version"],
        to_version=text["to_version"],
        lock_digest=text["lock_digest"],
        cases=tuple(cases),
        measured_difference=numbers["measured_difference"],
        difference_64bit=numbers["difference_64bit"],
    )


def read_system(root: Path, system: str) -> tuple[Record, ...]:
    """Read every licence record of one system; a missing file holds no records."""
    path = licence_path(root, system)
    if not path.exists():
        return ()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise LicenceError(f"{path}: {error}") from error
    if unknown := sorted(set(data) - {_TABLE}):
        raise LicenceError(f"{path}: unknown tables or keys: {', '.join(unknown)}")
    raw_records = data.get(_TABLE, [])
    if not isinstance(raw_records, list):
        raise LicenceError(f"{path}: {_TABLE} must be an array of tables ([[{_TABLE}]])")
    records = tuple(_record(path, number, raw) for number, raw in enumerate(raw_records, 1))
    seen: set[tuple[str, str]] = set()
    for number, entry in enumerate(records, 1):
        key = (entry.item, entry.output)
        if key in seen:
            raise LicenceError(f"{path}: record {number} repeats {entry.item} output {entry.output!r}")
        seen.add(key)
    return records


def read_all(root: Path) -> dict[str, tuple[Record, ...]]:
    """Every licence record, by system: one entry per file under ``tests/equivalence/licences/``."""
    folder = root / LICENCES
    if not folder.is_dir():
        return {}
    return {path.stem: read_system(root, path.stem) for path in sorted(folder.glob("*.toml"))}


def find(records: Iterable[Record], item: str | Item, output: str) -> Record | None:
    """The record of one item and named output, or None."""
    key = _item(item).key
    for record in records:
        if record.item == key and record.output == output:
            return record
    return None


def _toml_text(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_number(value: float | None, where: str) -> str:
    if value is None:
        raise LicenceError(f"{where}: a record needs every field before it is written")
    if not np.isfinite(value):
        raise LicenceError(f"{where}: {value!r} is not a finite difference")
    return repr(float(value))


def format_system(system: str, records: Iterable[Record]) -> str:
    """The TOML text of one system's licence records."""
    lines = [
        f"# Licence records for the {system} system.",
        "# Each entry is a [[licence]] table; the allowed amount is ten times measured_difference.",
        "# Written by `python -m hydro_fetch.equivalence.licence measure`.",
        "",
    ]
    for record in records:
        if empty := record.empty_fields():
            raise LicenceError(f"{record.item} output {record.output!r}: empty field(s): {', '.join(empty)}")
        cases = ", ".join(
            f"{{ case = {_toml_text(entry.case)}, digest = {_toml_text(entry.digest)} }}" for entry in record.cases
        )
        fields = [
            ("item", _toml_text(record.item)),
            ("output", _toml_text(record.output)),
            ("step", _toml_text(record.step)),
            ("reason", _toml_text(record.reason)),
            ("confirmed_by", _toml_text(record.confirmed_by)),
            ("confirmed_at", "" if record.confirmed_at is None else record.confirmed_at.isoformat()),
            ("library", _toml_text(record.library)),
            ("from_version", _toml_text(record.from_version)),
            ("to_version", _toml_text(record.to_version)),
            ("lock_digest", _toml_text(record.lock_digest)),
            ("cases", f"[{cases}]"),
            (
                "measured_difference",
                _toml_number(record.measured_difference, f"{record.item}: measured_difference"),
            ),
            ("difference_64bit", _toml_number(record.difference_64bit, f"{record.item}: difference_64bit")),
        ]
        lines.append(f"[[{_TABLE}]]")
        lines.extend(f"{name} = {value}" for name, value in fields)
        lines.append("")
    return "\n".join(lines)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _has_ruling(root: Path | None, kind: str, item: str, output: str, cases: Iterable[str]) -> bool:
    if root is None or not rulings.path(root).is_file():
        return False
    wanted = [parse_key(item).key, output, set(cases)]
    for entry in rulings.read(root).entries:
        if entry.kind != kind or entry.item != wanted[0] or entry.output != wanted[1]:
            continue
        if wanted[2] <= set(entry.cases):
            return True
    return False


def _write_problem(
    root: Path,
    system: str,
    record: Record,
    existing: tuple[Record, ...] | None = None,
    *,
    allow_growth: bool | None = None,
) -> str | None:
    """Why the record may not be written, or None; a missing record must still be complete."""
    if empty := record.empty_fields():
        return f"{record.item} output {record.output!r}: empty field(s): {', '.join(empty)}"
    previous_records = read_system(root, system) if existing is None else existing
    previous = find(previous_records, record.item, record.output)
    if (
        previous is not None
        and previous.measured_difference is not None
        and record.measured_difference is not None
        and record.measured_difference > previous.measured_difference
    ):
        agreed = allow_growth
        if agreed is None:
            agreed = _has_ruling(root, "tolerance", record.item, record.output, [entry.case for entry in record.cases])
        if not agreed:
            return (
                f"{record.item} output {record.output!r}: the measured difference grew from "
                f"{previous.measured_difference!r} to {record.measured_difference!r} without a ruling"
            )
    return None


def record_measurement(
    root: Path,
    system: str,
    record: Record,
    *,
    allow_growth: bool | None = None,
) -> Path:
    """Write one measured record into the system's file, refusing a grown difference without a ruling.

    A difference larger than the recorded one needs a ``tolerance`` ruling for the item, the output
    and the record's cases. A missing record is replaced only by a complete one. ``allow_growth``
    overrides the ruling lookup when a caller has already read the rulings file.
    """
    existing = read_system(root, system)
    problem = _write_problem(root, system, record, existing, allow_growth=allow_growth)
    if problem is not None:
        raise LicenceError(problem)
    kept = tuple(entry for entry in existing if not (entry.item == record.item and entry.output == record.output))
    updated = (*kept, record)
    path = licence_path(root, system)
    _atomic_write(path, format_system(system, updated).encode("utf-8"))
    return path


# ---- resolving the licences a test declares ----


def _case_digests(declaration: Declaration) -> dict[str, str]:
    return {name: lift_runner._case_spec(case)[1] for name, case in declaration.cases.items()}


def _operation_problem(measurement: operation_class.Measurement, step: str) -> str | None:
    if measurement.unknown_calls:
        names = sorted({call.call for call in measurement.unknown_calls})
        return f"the item has unknown call(s): {', '.join(names)}"
    matching = [found for found in measurement.steps if found.call == step]
    if not matching:
        return f"the step {step!r} is not among the measured calls"
    if all(found.operation_class == "elementwise" for found in matching):
        return f"the step {step!r} is elementwise, not a reduction or a resampling"
    return None


def _record_problem(
    declaration: Declaration,
    measurement: operation_class.Measurement,
    record: Record,
    lock_digest: str,
    digests: Mapping[str, str],
) -> str | None:
    if empty := record.empty_fields():
        return f"the record has empty field(s): {', '.join(empty)}"
    if record.lock_digest != lock_digest:
        return f"the record names another lock: {record.lock_digest}, current {lock_digest}"
    recorded = {entry.case: entry.digest for entry in record.cases}
    missing = sorted(set(declaration.cases) - set(recorded))
    if missing:
        return f"the record does not cover the case(s): {', '.join(missing)}"
    for name, digest in sorted(recorded.items()):
        if name not in digests:
            return f"the record names an unknown case: {name}"
        if digests[name] != digest:
            return f"the case {name!r} has another digest than the record names"
    return _operation_problem(measurement, record.step)


def resolve(
    root: Path,
    declaration: Declaration,
    picker: Callable[..., Mapping[str, Any]],
    declared: Mapping[str, Exact | Tolerance] | None = None,
    *,
    lock: Path | None = None,
) -> Resolution:
    """Resolve each output's declared licence from its record.

    ``declared`` maps an output name to ``Exact()`` or ``Tolerance()``; an output it does not name
    is Exact and is not checked. Every tolerance is checked against its record and resolves to a
    ``Tolerance`` of ten times the recorded measured difference, or to a VOID cause. An Exact
    output is never blocked by any of these checks.
    """
    declared = dict(declared or {})
    licences: dict[str, Exact | Tolerance] = {}
    voids: list[tuple[str, str]] = []
    for output, value in declared.items():
        if isinstance(value, Exact):
            licences[output] = Exact()
        elif not isinstance(value, Tolerance):
            raise TypeError(f"output {output!r}: a licence is Exact() or Tolerance(), not {type(value).__name__!r}")
    wanted = sorted(output for output, value in declared.items() if isinstance(value, Tolerance))
    if not wanted:
        return Resolution(licences, ())
    try:
        system = system_of(root, declaration.item)
        records = read_system(root, system)
    except LicenceError as error:
        records, problem = (), str(error)
    else:
        problem = None
    if problem is not None:
        for output in wanted:
            voids.append((output, f"no licence record: {problem}"))
        return Resolution(licences, tuple(voids))
    lock_file = environment.lock_path("test") if lock is None else Path(lock)
    lock_digest = environment.read_lock(lock_file).digest
    measurement = operation_class.measure(root, declaration, picker)
    digests = _case_digests(declaration)
    for output in wanted:
        record = find(records, declaration.item, output)
        if record is None:
            voids.append((output, f"no licence record for {declaration.item} output {output!r}"))
            continue
        cause = _record_problem(declaration, measurement, record, lock_digest, digests)
        if cause is not None:
            voids.append((output, cause))
            continue
        licences[output] = Tolerance(atol=record.allowed)
    return Resolution(licences, tuple(voids))


def record_problem(
    root: Path,
    declaration: Declaration,
    picker: Callable[..., Mapping[str, Any]],
    record: Record,
    *,
    lock: Path | None = None,
    check_lock: bool = True,
) -> str | None:
    """Why one record does not hold against the current declaration, cases and lock, or None.

    The same checks :func:`resolve` applies to one output's record, for a caller that is about to
    measure the record again under a new lock (``check_lock=False`` while the new lock is not yet
    recorded).
    """
    digests = _case_digests(declaration)
    if check_lock:
        lock_file = environment.lock_path("test") if lock is None else Path(lock)
        lock_digest = environment.read_lock(lock_file).digest
    else:
        lock_digest = record.lock_digest
    measurement = operation_class.measure(root, declaration, picker)
    return _record_problem(declaration, measurement, record, lock_digest, digests)


# ---- measuring one library moved to a neighbouring version ----


def _widen64(value: Any) -> Any:
    """The same plain value with single-precision numbers widened to 64-bit, as supporting evidence."""
    if isinstance(value, np.ndarray):
        if value.dtype.kind == "f" and value.dtype != np.dtype("float64"):
            return value.astype("float64")
        return value
    if isinstance(value, np.floating):
        return np.float64(value)
    if isinstance(value, Mapping):
        return {name: _widen64(item) for name, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_widen64(item) for item in value)
    if isinstance(value, list):
        return [_widen64(item) for item in value]
    return value


def _widened(declaration: Declaration) -> Declaration:
    cases = {
        name: Case(lambda chosen=case: _widen64(chosen.values()), case.build)
        for name, case in declaration.cases.items()
    }
    return Declaration(declaration.item, declaration.supporting, cases, declaration.adapted, declaration.prepare)


def _structural_cause(output: str, locked: Mapping[str, Any], moved: Mapping[str, Any]) -> str | None:
    from hydro_fetch.equivalence import compare
    from hydro_fetch.equivalence.reference_values import DIFFERENT, compare_old

    if set(locked) != set(moved):
        changed = sorted(set(locked) ^ set(moved), key=str)
        return f"the named outputs differ: {', '.join(changed)}"
    if compare_old(locked, moved)[output] != DIFFERENT:
        return None
    result = compare.compare({}, locked, moved).outputs[output]
    if result.missing_one_side:
        return "the missing values differ"
    return "coordinates, dtype or text differ"


def _moved_module(declaration: Declaration, picker: Callable[..., Any]) -> tuple[Path, str, str]:
    """The module file, declaration name and picker name, for a neighbouring-version run in a child."""
    import inspect

    module = inspect.getmodule(picker)
    picker_name = getattr(picker, "__name__", None)
    if module is None or not picker_name or getattr(module, picker_name, None) is not picker:
        raise LicenceError("the picker must be a module-level function to measure a neighbouring version")
    source = getattr(module, "__file__", None)
    if not source:
        raise LicenceError("the picker's module has no source file to run in another environment")
    declaration_name = next(
        (name for name, value in vars(module).items() if value is declaration),
        None,
    )
    if declaration_name is None:
        raise LicenceError("the declaration must be a module-level name to measure a neighbouring version")
    return Path(source), declaration_name, picker_name


_MOVED_CHILD = (
    "import importlib.util, pathlib, sys\n"
    "from hydro_fetch.equivalence import lift_runner, value_codec\n"
    "source, declaration_name, picker_name, root, case, target, widen = sys.argv[1:8]\n"
    "spec = importlib.util.spec_from_file_location('_moved_module', source)\n"
    "module = importlib.util.module_from_spec(spec)\n"
    "sys.modules['_moved_module'] = module\n"
    "spec.loader.exec_module(module)\n"
    "declaration = getattr(module, declaration_name)\n"
    "picker = getattr(module, picker_name)\n"
    "if widen == '1':\n"
    "    from hydro_fetch.equivalence.licence import _widened\n"
    "    declaration = _widened(declaration)\n"
    "from hydro_fetch.equivalence.reference_values import _calculation_settings\n"
    "with _calculation_settings('test'):\n"
    "    side = lift_runner.run_lift(pathlib.Path(root), declaration, picker, case=case)\n"
    "pathlib.Path(target).write_bytes(value_codec.encode(dict(side.outputs)))\n"
)


def _build_moved_environment(lock: environment.Lock, library: str, version: str, folder: Path) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        raise LicenceError("uv is needed to move one library to a neighbouring version, and it is not on PATH")
    python = folder / "bin" / "python"
    commands = [
        [uv, "venv", "--python", lock.python, "--clear", str(folder)],
        [uv, "pip", "sync", "--require-hashes", "--python", str(python), str(lock.path)],
        [uv, "pip", "install", "--no-deps", "--python", str(python), f"{library}=={version}"],
    ]
    for command in commands:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise LicenceError(
                f"{' '.join(command)} failed with exit {completed.returncode}: {completed.stderr.strip()}"
            )
    return python


def _run_moved_with(
    python: Path,
    root: Path,
    declaration: Declaration,
    picker: Callable[..., Any],
    *,
    case: str,
    widen: bool = False,
) -> Mapping[str, Any]:
    """Run one case in the moved environment ``python`` and read back its named outputs.

    ``declaration`` is the module-level declaration the child resolves by name; ``widen`` asks
    the child to widen its case values to 64-bit before running (the 64-bit comparison evidence).
    """
    from hydro_fetch.equivalence import value_codec

    source, declaration_name, picker_name = _moved_module(declaration, picker)
    settings = environment.read_settings()
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "outputs.npz"
        environ = {**os.environ, **dict(settings.process), "PYTHONPATH": str(environment.ROOT / "src")}
        completed = subprocess.run(
            [
                str(python),
                "-c",
                _MOVED_CHILD,
                str(source),
                declaration_name,
                picker_name,
                str(root),
                case,
                str(target),
                "1" if widen else "0",
            ],
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise LicenceError(
                f"the moved-version run failed with exit {completed.returncode}: {completed.stderr.strip()}"
            )
        return value_codec.decode(target.read_bytes())


def _moved_runner(python: Path, original: Declaration) -> Callable[..., Mapping[str, Any]]:
    """The runner signature :func:`measure` takes, backed by one built moved environment.

    The child resolves the module-level declaration by identity from ``original``; a widened
    declaration passed for the 64-bit measurement is widened inside the child instead.
    """

    def run(
        root: Path,
        declaration: Declaration,
        picker: Callable[..., Any],
        *,
        case: str,
        library: str,
        version: str,
        lock: Path,
    ) -> Mapping[str, Any]:
        return _run_moved_with(
            python,
            root,
            original,
            picker,
            case=case,
            widen=declaration is not original,
        )

    return run


def _run_case(
    root: Path,
    declaration: Declaration,
    picker: Callable[..., Mapping[str, Any]],
    case: str,
) -> tuple[Mapping[str, Any], str]:
    side = lift_runner.run_lift(root, declaration, picker, case=case)
    return dict(side.outputs), side.digests.case


def _numeric_difference(name: str, locked: Mapping[str, Any], moved: Mapping[str, Any]) -> float:
    from hydro_fetch.equivalence import compare

    result = compare.compare({}, locked, moved).outputs[name]
    return result.largest_difference or 0.0


def _classify_output(name: str, locked: Mapping[str, Any], moved: Mapping[str, Any]) -> tuple[str, float]:
    """Return ``(kind, difference)`` where kind is ``identical``, ``numbers`` or ``structural``."""
    from hydro_fetch.equivalence.reference_values import IDENTICAL, NUMBERS, compare_old

    kind = compare_old(locked, moved)[name]
    if kind == NUMBERS:
        return NUMBERS, _numeric_difference(name, locked, moved)
    if kind == IDENTICAL:
        return IDENTICAL, 0.0
    return "structural", 0.0


def measure(
    root: Path,
    declaration: Declaration,
    picker: Callable[..., Mapping[str, Any]],
    *,
    library: str,
    to_version: str,
    step: str,
    reason: str,
    confirmed_by: str,
    confirmed_at: datetime.date,
    outputs: Iterable[str] | None = None,
    cases: Iterable[str] | None = None,
    from_version: str | None = None,
    lock: Path | None = None,
    moved: Callable[..., Mapping[str, Any]] | None = None,
    registered: Callable[[Path, str], bool] | None = None,
) -> tuple[Measured, ...]:
    """Measure each output with one library moved to a neighbouring version.

    Settings, chunking and all other packages stay fixed. Coordinates, missing values, dtype and
    text must be identical for a tolerance; a numeric difference gives a record whose allowed
    amount is ten times the measured difference; zero difference gives no record. The first
    measurement of an output is refused when new code is already registered for the item. A
    difference whose rounding cause is unclear -- an unknown call, a step that is not among the
    measured calls or an elementwise one -- gives no tolerance either.
    """
    item = _item(declaration.item).key
    for label, value in (("step", step), ("reason", reason), ("confirmed_by", confirmed_by)):
        if not isinstance(value, str) or not value.strip():
            raise LicenceError(f"{item}: a tolerance needs a {label}")
    if not isinstance(confirmed_at, datetime.date) or isinstance(confirmed_at, datetime.datetime):
        raise LicenceError(f"{item}: confirmed_at must be a date")
    system = system_of(root, item)
    lock_file = environment.lock_path("test") if lock is None else Path(lock)
    lock_object = environment.read_lock(lock_file)
    locked_version = from_version or lock_object.pins.get(environment.canonical_name(library))
    if not locked_version:
        raise LicenceError(f"{lock_file}: the lock pins no {library!r}")
    if locked_version == to_version:
        raise LicenceError(f"{library}: the neighbouring version {to_version!r} is the locked version")
    from hydro_fetch.equivalence.reference_values import _calculation_settings

    is_registered = new_code_registered if registered is None else registered
    names = sorted(declaration.cases) if cases is None else list(cases)
    with _calculation_settings("test"):
        locked: dict[str, Mapping[str, Any]] = {}
        digests: dict[str, str] = {}
        for name in names:
            if name not in declaration.cases:
                raise LicenceError(f"{item}: unknown case {name!r}")
            locked[name], digests[name] = _run_case(root, declaration, picker, name)
        for name in names:
            if set(locked[name]) != set(locked[names[0]]):
                raise LicenceError(f"{item} case {name!r}: the named outputs differ between cases")
        if outputs is None:
            chosen = sorted(locked[names[0]], key=str)
        else:
            chosen = list(dict.fromkeys(outputs))
            for name in chosen:
                if name not in locked[names[0]]:
                    raise LicenceError(f"{item}: the picker names no output {name!r}")
        if is_registered(root, item):
            existing = read_system(root, system)
            for name in chosen:
                if find(existing, item, name) is None:
                    raise LicenceError(
                        f"{item} output {name!r}: new code is already registered for the item; "
                        "the first measurement must be taken before it"
                    )
        operation_cause = _operation_problem(operation_class.measure(root, declaration, picker), step)
        with contextlib.ExitStack() as stack:
            runner: Callable[..., Mapping[str, Any]]
            if moved is None:
                folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                python = _build_moved_environment(lock_object, library, to_version, folder / "env")
                runner = _moved_runner(python, declaration)
            else:
                runner = moved
            grabbed: dict[str, Mapping[str, Any]] = {}
            for name in names:
                grabbed[name] = dict(
                    runner(
                        root,
                        declaration,
                        picker,
                        case=name,
                        library=library,
                        version=to_version,
                        lock=lock_file,
                    )
                )
            widened = _widened(declaration)
            widened_locked: dict[str, Mapping[str, Any]] = {}
            widened_moved: dict[str, Mapping[str, Any]] = {}
            for name in names:
                widened_locked[name] = _run_case(root, widened, picker, name)[0]
                widened_moved[name] = dict(
                    runner(
                        root,
                        widened,
                        picker,
                        case=name,
                        library=library,
                        version=to_version,
                        lock=lock_file,
                    )
                )
    results: list[Measured] = []
    for name in chosen:
        structural: str | None = None
        difference = 0.0
        difference_64bit = 0.0
        for case_name in names:
            cause = _structural_cause(name, locked[case_name], grabbed[case_name])
            if cause is not None:
                structural = cause
                break
            kind, found = _classify_output(name, locked[case_name], grabbed[case_name])
            if kind == "structural":
                structural = "coordinates, dtype or text differ"
                break
            difference = max(difference, found)

        if structural is None:
            for case_name in names:
                if name in widened_locked[case_name] and name in widened_moved[case_name]:
                    _kind, found = _classify_output(name, widened_locked[case_name], widened_moved[case_name])
                    difference_64bit = max(difference_64bit, found)
        if structural is not None:
            results.append(Measured(name, None, None, structural, None))
            continue
        if difference == 0.0:
            results.append(Measured(name, 0.0, difference_64bit, None, None))
            continue
        if operation_cause is not None:
            results.append(Measured(name, None, None, operation_cause, None))
            continue
        record = Record(
            item=item,
            output=name,
            step=step,
            reason=reason,
            confirmed_by=confirmed_by,
            confirmed_at=confirmed_at,
            library=library,
            from_version=locked_version,
            to_version=to_version,
            lock_digest=lock_object.digest,
            cases=tuple(CaseDigest(case_name, digests[case_name]) for case_name in names),
            measured_difference=difference,
            difference_64bit=difference_64bit,
        )
        results.append(Measured(name, difference, difference_64bit, None, record))
    return tuple(results)


# ---- the command line ----


def _load_module(path: Path) -> Any:
    from hydro_fetch.equivalence.reference_values import ReferenceValueError, load_module_file

    try:
        return load_module_file(path, prefix="_licence_module")
    except ReferenceValueError as error:
        raise LicenceError(str(error)) from error


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.equivalence.licence",
        description="Measure a tolerance with one library moved to a neighbouring version.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    measure_parser = commands.add_parser("measure", help="measure one item's outputs and record tolerances")
    measure_parser.add_argument("--root", default=".", help="the repository root")
    measure_parser.add_argument("--module", required=True, help="the module file that declares the test")
    measure_parser.add_argument("--declaration", required=True, help="the declaration's module-level name")
    measure_parser.add_argument("--picker", required=True, help="the picker's module-level name")
    measure_parser.add_argument("--library", required=True)
    measure_parser.add_argument("--to-version", required=True)
    measure_parser.add_argument("--step", required=True)
    measure_parser.add_argument("--reason", required=True)
    measure_parser.add_argument("--confirmed-by", required=True)
    measure_parser.add_argument("--confirmed-at", required=True)
    measure_parser.add_argument("--output", action="append", default=None)
    measure_parser.add_argument("--case", action="append", default=None)
    parsed = parser.parse_args(argv)
    root = Path(parsed.root).resolve()
    try:
        module = _load_module(Path(parsed.module))
        declaration = getattr(module, parsed.declaration)
        picker = getattr(module, parsed.picker)
        measured = measure(
            root,
            declaration,
            picker,
            library=parsed.library,
            to_version=parsed.to_version,
            step=parsed.step,
            reason=parsed.reason,
            confirmed_by=parsed.confirmed_by,
            confirmed_at=datetime.date.fromisoformat(parsed.confirmed_at),
            outputs=parsed.output,
            cases=parsed.case,
        )
        system = system_of(root, declaration.item)
        refused = False
        lines: list[str] = []
        records: list[Record] = []
        for result in measured:
            if result.structural is not None:
                lines.append(f"{result.output}: no tolerance: {result.structural}")
                refused = True
            elif result.record is None:
                lines.append(f"{result.output}: no difference; the output is Exact()")
            else:
                records.append(result.record)
        existing = read_system(root, system)
        problems = [
            problem for record in records if (problem := _write_problem(root, system, record, existing)) is not None
        ]
        if refused or problems:
            for line in lines:
                print(line)
            for problem in problems:
                print(f"error: {problem}", file=sys.stderr)
            return 1
        for record in records:
            path = record_measurement(root, system, record)
            lines.append(
                f"{record.output}: recorded in {path}: measured difference {record.measured_difference!r}, "
                f"allowed {record.allowed!r}"
            )
        for line in lines:
            print(line)
    except (LicenceError, OSError, ValueError, TypeError, AttributeError, ImportError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
