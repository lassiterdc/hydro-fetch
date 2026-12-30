"""Read the verdict register: one TOML file per legacy file under ``tests/equivalence/register``."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from hydro_fetch.equivalence.corpus_record import RECORDS, Item
from hydro_fetch.equivalence.range_cutter import CorpusError
from hydro_fetch.markers import promotable

REGISTER = f"{RECORDS}/register"
SHARED = ("systems.toml", "absorbed.toml")
VERDICTS = ("scope-in", "scope-out", "discard")
TREATMENTS = ("kept", "dropped", "prose")
_ROW = {
    "lines",
    "digest",
    "verdict",
    "reason",
    "commented",
    "system",
    "destination",
    "gate",
    "obvious",
    "same_as",
    "parts",
}
_DESTINATION = {"project", "member", "record", "commit", "blocking", "date"}
_GATE = {"date", "quote"}
_COMMENTED = {"lines", "treatment"}
_PART = {"lines", "system", "holds"}


class Owner(NamedTuple):
    """One system's claim on some lines of a row: a part, or the lines no part names."""

    lines: tuple[tuple[int, int], ...]
    system: str | None


def line_ranges(value: Any) -> tuple[tuple[int, int], ...]:
    """Normalize a declaration's lines into a sorted tuple of inclusive ``(first, last)`` pairs."""
    if value is None:
        return ()
    if isinstance(value, str | bytes) or not isinstance(value, Iterable):
        raise ValueError(f"lines must be pairs of line numbers, not {type(value).__name__}")
    pairs: list[tuple[int, int]] = []
    for entry in value:
        if isinstance(entry, str | bytes) or not isinstance(entry, Iterable):
            raise ValueError(f"lines must be pairs of line numbers: {entry!r}")
        numbers = list(entry)
        if len(numbers) != 2 or not all(type(number) is int for number in numbers):
            raise ValueError(f"lines must be pairs of line numbers: {entry!r}")
        first, last = numbers
        if first < 1 or first > last:
            raise ValueError(f"lines must be [first, last] with 1 <= first <= last: {entry!r}")
        pairs.append((first, last))
    return tuple(sorted(pairs))


def lines_text(lines: Iterable[tuple[int, int]]) -> str:
    """Render line ranges as ``220-223`` or ``273``, joined by commas."""
    return ", ".join(f"{first}-{last}" if first != last else str(first) for first, last in lines)


def _row_system(row: Row) -> str | None:
    system = row.get("system")
    return str(system) if system else None


def _parts(row: Row) -> list[tuple[tuple[int, int], str | None]]:
    found: list[tuple[tuple[int, int], str | None]] = []
    for part in row.values.get("parts", []) or []:
        first, last = part["lines"]
        found.append(((first, last), part["system"]))
    return sorted(found, key=lambda entry: entry[0])


def _kept_ranges(row: Row) -> tuple[tuple[int, int], ...]:
    kept: list[tuple[int, int]] = []
    cursor = row.item.first
    for (first, last), _ in _parts(row):
        if last < cursor:
            continue
        if first > cursor:
            kept.append((cursor, first - 1))
        cursor = max(cursor, last + 1)
    if cursor <= row.item.last:
        kept.append((cursor, row.item.last))
    return tuple(kept)


def owners(row: Row) -> list[Owner]:
    """The line ranges of the row with their systems: each part, and the lines no part names."""
    found = [Owner(((first, last),), system) for (first, last), system in _parts(row)]
    kept = _kept_ranges(row)
    if kept:
        found.append(Owner(kept, _row_system(row)))
    found.sort(key=lambda owner: owner.lines[0][0])
    return found


def owner_of(row: Row, lines: Any = ()) -> Owner | None:
    """The system that owns a comparison's lines, or None when no single system owns them.

    Empty ``lines`` names the lines the row keeps for itself: every line no part names.
    """
    blocks = owners(row)
    chosen = line_ranges(lines)
    if not chosen:
        kept = _kept_ranges(row)
        if not kept:
            return None
        return Owner(kept, _row_system(row))
    for first, last in chosen:
        if first < row.item.first or last > row.item.last:
            return None
    systems: set[str | None] = set()
    for first, last in chosen:
        for number in range(first, last + 1):
            for owner in blocks:
                if any(low <= number <= high for low, high in owner.lines):
                    systems.add(owner.system)
                    break
            else:
                return None
    if len(systems) != 1:
        return None
    return Owner(chosen, systems.pop())


def covered_units(row: Row, lines: Any = ()) -> tuple[Owner, ...] | None:
    """The owner units a comparison's lines cover, or None when they cover no exact union of units.

    Empty ``lines`` covers the unit the row keeps for itself: every line no part names. A
    comparison may cover one unit or the exact union of several units of one system.
    """
    blocks = owners(row)
    chosen = line_ranges(lines)
    covered: list[Owner] = []
    union: set[int] = set()
    declared = {number for first, last in chosen for number in range(first, last + 1)}
    if not chosen:
        kept = _kept_ranges(row)
        if not kept:
            return None
        for owner in blocks:
            if owner.lines == kept:
                covered.append(owner)
        return tuple(covered) if covered else None
    for owner in blocks:
        numbers = {number for first, last in owner.lines for number in range(first, last + 1)}
        if numbers <= declared:
            covered.append(owner)
            union |= numbers
    if not covered or union != declared:
        return None
    if len({owner.system for owner in covered}) != 1:
        return None
    return tuple(covered)


@dataclass(frozen=True)
class Row:
    item: Item
    values: dict[str, Any]

    def get(self, name: str) -> Any:
        """The value of a field, where an empty value counts as absent."""
        value = self.values.get(name)
        if isinstance(value, str):
            value = value.strip()
        return value or None


@dataclass(frozen=True)
class System:
    """One system of the fixed list, with whether it has at least one plan and all plans complete."""

    name: str
    sentence: str
    complete: bool


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise CorpusError(f"{path}: {error}") from error


def _closed(where: str, table: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(table, dict):
        raise CorpusError(f"{where}: not a table: {table!r}")
    if unknown := sorted(table.keys() - allowed):
        raise CorpusError(f"{where}: unknown field(s): {unknown}")
    return table


def _span(where: str, value: Any) -> tuple[int, int]:
    if not (isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)):
        raise CorpusError(f"{where}: lines must be [first, last]")
    first, last = value
    if first < 1 or first > last:
        raise CorpusError(f"{where}: lines must be [first, last] with 1 <= first <= last")
    return first, last


def read_file(path: Path, legacy_path: str) -> list[Row]:
    content = _toml(path)
    _closed(str(path), content, {"legacy_file", "item"})
    if content.get("legacy_file") != legacy_path:
        raise CorpusError(f"{path}: legacy_file is {content.get('legacy_file')!r}, the path says {legacy_path!r}")
    rows = []
    for table in content.get("item", []):
        _closed(str(path), table, _ROW)
        first, last = _span(str(path), table.get("lines"))
        _closed(str(path), table.get("destination", {}), _DESTINATION)
        _closed(str(path), table.get("gate", {}), _GATE)
        parts = table.get("parts", [])
        if not isinstance(parts, list):
            raise CorpusError(f"{path}: parts must be an array of tables")
        for part in parts:
            if not isinstance(part, dict):
                raise CorpusError(f"{path}: a part must be a table")
            _closed(f"{path}: part", part, _PART)
            missing = [name for name in ("lines", "system", "holds") if name not in part]
            if missing:
                raise CorpusError(f"{path}: a part is missing {', '.join(missing)}")
            _span(f"{path}: part", part["lines"])
            if not isinstance(part["system"], str) or not part["system"].strip():
                raise CorpusError(f"{path}: a part needs a non-empty system")
            if not isinstance(part["holds"], str) or not part["holds"].strip():
                raise CorpusError(f"{path}: a part needs a non-empty holds")
        for run in table.get("commented", []):
            _closed(str(path), run, _COMMENTED)
            _span(str(path), run.get("lines"))
            if run.get("treatment") not in TREATMENTS:
                raise CorpusError(f"{path}: unknown treatment {run.get('treatment')!r}")
        rows.append(Row(Item(legacy_path, first, last), table))
    return rows


def register_files(root: Path) -> dict[str, Path]:
    """Legacy path to register file, for every file present."""
    base = root / REGISTER
    return {
        file.relative_to(base).as_posix().removesuffix(".toml"): file
        for file in sorted(base.rglob("*.toml"))
        if file.relative_to(base).as_posix() not in SHARED
    }


def systems(root: Path) -> set[str]:
    return {entry["name"] for entry in _toml(root / REGISTER / "systems.toml").get("system", [])}


def system_records(root: Path) -> list[System]:
    """Every system of ``systems.toml``, in file order, including its ``complete`` field."""
    path = root / REGISTER / "systems.toml"
    content = _toml(path)
    _closed(str(path), content, {"system"})
    entries = content.get("system", [])
    if not isinstance(entries, list):
        raise CorpusError(f"{path}: system must be an array of tables")
    found: list[System] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise CorpusError(f"{path}: a system must be a table")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CorpusError(f"{path}: a system needs a non-empty name")
        sentence = entry.get("sentence", "")
        if not isinstance(sentence, str):
            raise CorpusError(f"{path}: {name}: sentence must be text")
        complete = entry.get("complete", False)
        if type(complete) is not bool:
            raise CorpusError(f"{path}: {name}: complete must be true or false")
        found.append(System(name, sentence, complete))
    if len({entry.name for entry in found}) != len(found):
        raise CorpusError(f"{path}: a system name is repeated")
    return found


def _toml_value(value: Any, where: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item, where) for item in value) + "]"
    raise CorpusError(f"{where}: a systems.toml value must be text, a number, a boolean or a list")


def write_complete(root: Path, values: Mapping[str, bool]) -> Path:
    """Write the ``complete`` field of each named system and leave every other field as it is."""
    path = root / REGISTER / "systems.toml"
    content = _toml(path)
    _closed(str(path), content, {"system"})
    entries = content.get("system", [])
    if not isinstance(entries, list):
        raise CorpusError(f"{path}: system must be an array of tables")
    known = {entry.get("name") for entry in entries if isinstance(entry, dict)}
    if unknown := sorted(set(values) - known):
        raise CorpusError(f"{path}: no system named {', '.join(unknown)}")
    for name, value in values.items():
        if type(value) is not bool:
            raise CorpusError(f"{path}: {name}: complete must be true or false")
    lines: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise CorpusError(f"{path}: a system must be a table")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CorpusError(f"{path}: a system needs a non-empty name")
        updated = dict(entry)
        if name in values:
            updated["complete"] = values[name]
        ordered: dict[str, Any] = {key: updated[key] for key in ("name", "sentence", "complete") if key in updated}
        ordered.update({key: value for key, value in updated.items() if key not in ordered})
        lines.append("[[system]]")
        lines.extend(f"{key} = {_toml_value(value, str(path))}" for key, value in ordered.items())
        lines.append("")
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path


def absorbed(root: Path) -> list[dict[str, Any]]:
    return _toml(root / REGISTER / "absorbed.toml").get("absorbed", [])


@promotable("equivalence")
def verdicts(root: Path) -> dict[str, str]:
    """Item key to verdict, for every register row."""
    return {
        row.item.key: row.get("verdict") or ""
        for legacy_path, file in register_files(root).items()
        for row in read_file(file, legacy_path)
    }
