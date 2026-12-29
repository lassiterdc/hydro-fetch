"""Read the verdict register: one TOML file per legacy file under ``tests/equivalence/register``."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
}
_DESTINATION = {"project", "member", "record", "commit", "blocking", "date"}
_GATE = {"date", "quote"}
_COMMENTED = {"lines", "treatment"}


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
    return value[0], value[1]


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
