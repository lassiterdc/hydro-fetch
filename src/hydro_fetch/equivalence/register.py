"""Read the verdict register: one TOML file per legacy file under ``tests/equivalence/register``."""

from __future__ import annotations

import tomllib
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
_ROW = {"lines", "digest", "verdict", "reason", "commented", "system", "destination", "gate", "obvious"}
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
