"""Tracked text copies of legacy ranges, and the check that says which copy of the truth moved."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from hydro_fetch.equivalence.corpus_record import (
    RECORDS,
    Check,
    Clean,
    Findings,
    Item,
    Result,
    parse_key,
    write_json,
)
from hydro_fetch.equivalence.range_cutter import RULE, CorpusError, cut_range, label
from hydro_fetch.markers import promotable

STORE = f"{RECORDS}/extractions"
_TEXT = re.compile(r"^(\d+)-(\d+)\.txt$")
_ADAPTED = re.compile(r"^(\d+-\d+)(\.adapted\.txt|\.diff)$")


def text_path(root: Path, item: Item, suffix: str = ".txt") -> Path:
    return root / STORE / item.path / f"{item.first}-{item.last}{suffix}"


def _read_record(folder: Path) -> dict[str, dict[str, str]]:
    path = folder / "record.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise CorpusError(f"{path}: {error}") from error


def stored_keys(root: Path) -> list[str]:
    """The item keys that have a stored text."""
    base = root / STORE
    return sorted(
        f"{path.parent.relative_to(base).as_posix()}:{match[1]}-{match[2]}"
        for path in base.rglob("*.txt")
        if (match := _TEXT.match(path.name))
    )


@promotable("equivalence")
def write(root: Path, keys: Iterable[str]) -> None:
    """Store the text of each key and drop the stored text of every other key.

    Adapted copies and their diffs are written by a person and are never removed.
    """
    wanted = {parse_key(key) for key in keys}
    for key in stored_keys(root):
        if parse_key(key) not in wanted:
            text_path(root, parse_key(key)).unlink()
    for path in (root / STORE).rglob("record.json"):
        path.unlink()
    records: dict[Path, dict[str, dict[str, str]]] = {}
    for item in sorted(wanted, key=lambda i: (i.path, i.first)):
        data = cut_range(root, item.path, item.first, item.last)
        target = text_path(root, item)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        records.setdefault(target.parent, {})[f"{item.first}-{item.last}"] = {
            "cut": label(RULE, data),
            "text": label(RULE, target.read_bytes()),
        }
    for folder, record in records.items():
        write_json(folder / "record.json", record)


def _compare(root: Path, item: Item, record: dict[str, str]) -> str | None:
    stored = text_path(root, item)
    if not stored.exists():
        return "the stored text is missing"
    prefix = label(RULE, b"").rsplit(":", 1)[0] + ":"
    if not all(record.get(name, "").startswith(prefix) for name in ("cut", "text")):
        return "the record was made under an older rule"
    try:
        source = label(RULE, cut_range(root, item.path, item.first, item.last))
    except (CorpusError, OSError):
        source = None
    text = label(RULE, stored.read_bytes())
    recorded = record["cut"] if record["cut"] == record["text"] else None
    if source == text == recorded:
        return None
    if text == recorded:
        return "the legacy source moved"
    if source == recorded:
        return "the stored text moved"
    if source == text:
        return "the record moved"
    return "the source, the stored text and the record all differ"


@promotable("equivalence")
def check(root: Path) -> Result:
    base = root / STORE
    findings: list[str] = []
    recorded: set[str] = set()
    for record_file in sorted(base.rglob("record.json")):
        folder = record_file.parent
        path = folder.relative_to(base).as_posix()
        for span, record in _read_record(folder).items():
            item = parse_key(f"{path}:{span}")
            recorded.add(item.key)
            if problem := _compare(root, item, record):
                findings.append(f"{item.key}: {problem}")
    for file in sorted(p for p in base.rglob("*") if p.is_file() and p.name != "record.json"):
        path = file.parent.relative_to(base).as_posix()
        name = file.relative_to(root).as_posix()
        if match := _TEXT.match(file.name):
            if f"{path}:{match[1]}-{match[2]}" not in recorded:
                findings.append(f"{name}: nobody recorded this file")
        elif match := _ADAPTED.match(file.name):
            span, suffix = match[1], match[2]
            partner = ".diff" if suffix == ".adapted.txt" else ".adapted.txt"
            if not (file.parent / f"{span}{partner}").exists():
                findings.append(f"{name}: its {partner} file is missing")
            elif not (file.parent / f"{span}.txt").exists():
                findings.append(f"{name}: the stored text it changes is gone")
        else:
            findings.append(f"{name}: nobody recorded this file")
    if findings:
        return Findings(tuple(findings))
    return Clean({"texts": len(recorded)})


STORE_CHECK = Check("stored texts", "corpus record", check)
