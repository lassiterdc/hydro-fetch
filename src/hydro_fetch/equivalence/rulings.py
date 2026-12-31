"""The rulings file: which old results the tests accept, for one output on named cases.

``read(root)`` parses ``tests/equivalence/rulings.toml``, which starts empty. Each entry names a
kind (``defect``, ``tolerance``, ``renewal`` or ``unverified``), the legacy item, one named output,
the named cases, the decision, the date and the words it was given in. ``Rulings.for_output``
returns the entries that govern one output on one case, so an entry for one output or case never
excuses another.

A defect is ``kept`` or ``corrected``: ``kept`` requires the new value to equal the old one, so a
difference is OLD-WRONG-PRESERVED; ``corrected`` accepts a difference only when the test's own
hand-worked check says the new value is right. ``Rulings.validate`` refuses an entry that names an
item, output or case no test declares.
"""

from __future__ import annotations

import datetime
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from hydro_fetch.equivalence.corpus_record import RECORDS, parse_key

RULINGS = f"{RECORDS}/rulings.toml"
KINDS = ("defect", "tolerance", "renewal", "unverified")
DEFECT_DECISIONS = ("kept", "corrected")
FIELDS = ("kind", "item", "output", "cases", "decision", "date", "words")
_TABLE = "ruling"


class RulingError(ValueError):
    """A rulings file that cannot be read, a malformed entry, or an entry naming nothing declared."""


@dataclass(frozen=True)
class Ruling:
    """One entry of the rulings file."""

    kind: str
    item: str
    output: str
    cases: tuple[str, ...]
    decision: str
    date: datetime.date
    words: str


@dataclass(frozen=True)
class Target:
    """What a test declares: its legacy item, the outputs its picker names and its case names."""

    item: str
    outputs: Iterable[str]
    cases: Iterable[str]


@dataclass(frozen=True)
class Rulings:
    """The entries of one rulings file, in file order."""

    path: Path
    entries: tuple[Ruling, ...]

    def for_output(self, item: str, output: str, case: str) -> tuple[Ruling, ...]:
        """The entries governing one named output on one case, in file order."""
        return tuple(
            entry for entry in self.entries if entry.item == item and entry.output == output and case in entry.cases
        )

    def for_item(self, item: str) -> tuple[Ruling, ...]:
        """Every entry naming one legacy item, in file order."""
        return tuple(entry for entry in self.entries if entry.item == item)

    def validate(self, targets: Iterable[Target]) -> None:
        """Refuse an entry that names an item, output or case the targets do not declare."""
        declared: dict[str, tuple[set[str], set[str]]] = {}
        for target in targets:
            outputs, cases = declared.setdefault(target.item, (set(), set()))
            outputs.update(target.outputs)
            cases.update(target.cases)
        problems: list[str] = []
        for number, entry in enumerate(self.entries, 1):
            where = f"entry {number} ({entry.kind} {entry.item} {entry.output})"
            if entry.item not in declared:
                problems.append(f"{where}: no item {entry.item!r} exists")
                continue
            outputs, cases = declared[entry.item]
            if entry.output not in outputs:
                problems.append(f"{where}: no output {entry.output!r} exists for {entry.item}")
            for case in entry.cases:
                if case not in cases:
                    problems.append(f"{where}: no case {case!r} exists for {entry.item}")
        if problems:
            raise RulingError(f"{self.path}: " + "; ".join(problems))


def path(root: Path) -> Path:
    """The rulings file of the repository at ``root``."""
    return root / RULINGS


def read(root: Path, *, targets: Iterable[Target] | None = None) -> Rulings:
    """Read the rulings file of the repository at ``root``.

    An empty file gives no entries. With ``targets``, every entry is also checked to name an item,
    output and case that a target declares; an entry naming nothing existing is refused.
    """
    rulings_path = path(root)
    try:
        raw = rulings_path.read_bytes()
    except OSError as error:
        raise RulingError(f"{rulings_path}: cannot be read: {error}") from error
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise RulingError(f"{rulings_path}: {error}") from error
    if unknown := sorted(set(data) - {_TABLE}):
        raise RulingError(f"{rulings_path}: unknown tables or keys: {', '.join(unknown)}")
    raw_entries = data.get(_TABLE, [])
    if not isinstance(raw_entries, list):
        raise RulingError(f"{rulings_path}: {_TABLE} must be an array of tables ([[{_TABLE}]])")
    entries = tuple(_entry(rulings_path, number, raw) for number, raw in enumerate(raw_entries, 1))
    _refuse_duplicates(rulings_path, entries)
    rulings = Rulings(rulings_path, entries)
    if targets is not None:
        rulings.validate(targets)
    return rulings


def _entry(path: Path, number: int, raw: object) -> Ruling:
    where = f"{path}: entry {number}"
    if not isinstance(raw, dict):
        raise RulingError(f"{where}: must be a table")
    if unknown := sorted(set(raw) - set(FIELDS)):
        raise RulingError(f"{where}: unknown fields: {', '.join(str(name) for name in unknown)}")
    missing = [name for name in FIELDS if name not in raw]
    if missing:
        raise RulingError(f"{where}: lacks fields: {', '.join(missing)}")

    kind = raw["kind"]
    if not isinstance(kind, str) or kind not in KINDS:
        raise RulingError(f"{where}: kind must be one of {', '.join(KINDS)}, not {kind!r}")

    item = raw["item"]
    if not isinstance(item, str):
        raise RulingError(f"{where}: item must be an item key")
    try:
        parse_key(item)
    except ValueError as error:
        raise RulingError(f"{where}: {error}") from error

    output = raw["output"]
    if not isinstance(output, str) or not output.strip():
        raise RulingError(f"{where}: output must be a non-empty name")

    cases = raw["cases"]
    if not isinstance(cases, list) or not cases or not all(isinstance(case, str) and case.strip() for case in cases):
        raise RulingError(f"{where}: cases must be a non-empty list of case names")
    if len(set(cases)) != len(cases):
        raise RulingError(f"{where}: cases names a case twice")

    decision = raw["decision"]
    if not isinstance(decision, str) or not decision.strip():
        raise RulingError(f"{where}: decision must be non-empty text")
    if kind == "defect" and decision not in DEFECT_DECISIONS:
        raise RulingError(f"{where}: a defect decision must be one of {', '.join(DEFECT_DECISIONS)}, not {decision!r}")

    date = raw["date"]
    if not isinstance(date, datetime.date) or isinstance(date, datetime.datetime):
        raise RulingError(f"{where}: date must be a TOML date (YYYY-MM-DD)")

    words = raw["words"]
    if not isinstance(words, str) or not words.strip():
        raise RulingError(f"{where}: words must be non-empty text")

    return Ruling(kind, item, output, tuple(cases), decision, date, words)


def _refuse_duplicates(path: Path, entries: tuple[Ruling, ...]) -> None:
    seen: dict[tuple[str, str, str], set[str]] = {}
    for number, entry in enumerate(entries, 1):
        key = (entry.kind, entry.item, entry.output)
        covered = seen.setdefault(key, set())
        if shared := sorted(covered & set(entry.cases)):
            raise RulingError(
                f"{path}: entry {number} repeats a {entry.kind} ruling for {entry.item} {entry.output} "
                f"on cases {', '.join(shared)}"
            )
        covered.update(entry.cases)
