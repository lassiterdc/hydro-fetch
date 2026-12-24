"""The one place that cuts a line range, with each line's own terminator."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from hydro_fetch.markers import promotable

RULE = "lines-inclusive"
VERSION = 1


class CorpusError(ValueError):
    """A record, a range or a legacy tree that cannot be used."""


@promotable("equivalence")
def tracked_files(root: Path, pathspec: str) -> list[str]:
    """Paths under `pathspec` that version control tracks in `root`, sorted."""
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", pathspec], capture_output=True, check=True
    ).stdout
    return sorted(name.decode("utf-8") for name in out.split(b"\0") if name)


def split_lines(data: bytes) -> list[bytes]:
    """Split into lines that keep their terminators."""
    return data.splitlines(keepends=True)


def check_line_count(path: str, data: bytes) -> None:
    """Refuse a text file whose lines differ when counted as text and as bytes."""
    if b"\0" in data:
        return
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return
    as_text, as_bytes = len(text.splitlines()), len(data.splitlines())
    if as_text != as_bytes:
        raise CorpusError(f"{path}: {as_text} lines as text and {as_bytes} as bytes")


@promotable("equivalence")
def cut_range(root: Path, path: str, first: int, last: int) -> bytes:
    """Lines `first` to `last` of a tracked file, counted from 1, exactly as stored."""
    if path not in tracked_files(root, path):
        raise CorpusError(f"{path}: not tracked")
    data = (root / path).read_bytes()
    check_line_count(path, data)
    lines = split_lines(data)
    if not 1 <= first <= last <= len(lines):
        raise CorpusError(f"{path}: lines {first}-{last} are outside 1-{len(lines)}")
    return b"".join(lines[first - 1 : last])


def label(rule: str, data: bytes) -> str:
    """A digest that names the rule that produced its bytes."""
    return f"{rule}:{VERSION}:{hashlib.sha256(data).hexdigest()}"
