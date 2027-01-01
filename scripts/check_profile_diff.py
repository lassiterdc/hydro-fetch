#!/usr/bin/env python3
"""Gate the versioned forms: classify every field and refuse a careless change.

Compares the product profile ``src/hydro_fetch/product/profile.yaml`` and the result form
``src/hydro_fetch/product/result.yaml`` with their versions at ``--base``. The ``text`` of an entry is not
compared. Exit 0 means clean, 1 means the change is refused, 2 means a file cannot be read. With no earlier file at the base
revision it checks the field classification only. ``--profile`` and ``--result`` select the files
to check; with neither, both shipped files are checked.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
PROFILE_RELATIVE = Path("src/hydro_fetch/product/profile.yaml")
RESULT_RELATIVE = Path("src/hydro_fetch/product/result.yaml")

VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)$")
DETERMINISM = ("deterministic", "volatile")
SUBSUMPTION = ("exact", "contains", "not_compared")
PART_NAMES = ("fields", "axis_roles", "classes", "formats")
RESULT_PART_NAMES = ("fields",)


class UnreadableError(Exception):
    """A profile or base revision cannot be read."""


def _mapping(document: Any, label: str) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise UnreadableError(f"{label}: expected a mapping")
    return document


def read_profile(path: Path) -> dict[str, Any]:
    """Read one profile YAML file, or raise ``UnreadableError``."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UnreadableError(f"{path}: cannot read: {exc}") from exc
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise UnreadableError(f"{path}: invalid YAML: {exc}") from exc
    return _mapping(document, str(path))


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except UnicodeDecodeError as exc:
        raise UnreadableError(f"git {' '.join(args)}: output is not valid UTF-8: {exc}") from exc


def read_base_profile(path: Path, base: str) -> dict[str, Any] | None:
    """Return the profile at `base`, or None when that revision has no profile file."""
    resolved = path.resolve()
    probe = _git(resolved.parent, "rev-parse", "--show-toplevel")
    if probe.returncode != 0:
        raise UnreadableError(f"{path}: not inside a git repository: {probe.stderr.strip()}")
    repo = Path(probe.stdout.strip()).resolve()
    relative = resolved.relative_to(repo).as_posix()
    verify = _git(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
    if verify.returncode != 0:
        raise UnreadableError(f"base revision {base!r} cannot be read: {verify.stderr.strip()}")
    present = _git(repo, "cat-file", "-e", f"{base}:{relative}")
    if present.returncode != 0:
        return None
    shown = _git(repo, "show", f"{base}:{relative}")
    if shown.returncode != 0:
        raise UnreadableError(f"{base}:{relative} cannot be read: {shown.stderr.strip()}")
    try:
        document = yaml.safe_load(shown.stdout)
    except yaml.YAMLError as exc:
        raise UnreadableError(f"{base}:{relative}: invalid YAML: {exc}") from exc
    return _mapping(document, f"{base}:{relative}")


def classification_errors(document: dict[str, Any]) -> list[str]:
    """Return one message per field lacking a valid determinism or subsumption value."""
    fields = document.get("fields")
    if not isinstance(fields, dict):
        return ["fields: must be a mapping of field entries"]
    errors: list[str] = []
    for name, entry in fields.items():
        label = f"fields.{name}"
        if not isinstance(entry, dict):
            errors.append(f"{label}: entry must be a mapping")
            continue
        for key, allowed in (("determinism", DETERMINISM), ("subsumption", SUBSUMPTION)):
            value = entry.get(key)
            if not isinstance(value, str) or value not in allowed:
                errors.append(f"{label}: missing or invalid {key} {value!r}")
    return errors


def _parse_version(document: dict[str, Any], label: str) -> tuple[int, int]:
    value = document.get("version")
    if not isinstance(value, str) or not VERSION_PATTERN.match(value):
        raise UnreadableError(f"{label}: version {value!r} is not MAJOR.MINOR")
    match = VERSION_PATTERN.match(value)
    assert match is not None
    return int(match.group(1)), int(match.group(2))


def _part_mapping(document: dict[str, Any], part: str, label: str) -> dict[str, Any]:
    value = document.get(part, {})
    if not isinstance(value, dict):
        raise UnreadableError(f"{label}: {part} must be a mapping")
    return value


def _without_text(entry: Any) -> Any:
    """Return an entry without its `text`, which says what it is and is no part of the form."""
    return {key: value for key, value in entry.items() if key != "text"} if isinstance(entry, dict) else entry


def compare(old: dict[str, Any], new: dict[str, Any], parts: tuple[str, ...] = PART_NAMES) -> list[str]:
    """Return the refusal messages for changing `old` into `new`."""
    errors = classification_errors(new)
    old_version = _parse_version(old, "base profile")
    new_version = _parse_version(new, "profile")
    if new_version < old_version:
        errors.append(f"version: {new.get('version')} goes down from {old.get('version')}")
    major = new_version[0] > old_version[0]
    minor = major or (new_version[0] == old_version[0] and new_version[1] > old_version[1])
    for part in parts:
        before = _part_mapping(old, part, "base profile")
        after = _part_mapping(new, part, "profile")
        for name in before:
            if name not in after:
                if not major:
                    errors.append(f"{part}.{name}: removed without a MAJOR version increase")
            elif _without_text(before[name]) != _without_text(after[name]) and not major:
                errors.append(f"{part}.{name}: changed without a MAJOR version increase")
        for name in after:
            if name not in before and not minor:
                errors.append(f"{part}.{name}: added without a MINOR version increase")
    return errors


def _check(path: Path, base: str | None, parts: tuple[str, ...]) -> list[str]:
    current = read_profile(path)
    earlier = read_base_profile(path, base) if base else None
    return classification_errors(current) if earlier is None else compare(earlier, current, parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="git revision holding the earlier forms")
    parser.add_argument("--profile", help="path to the current profile")
    parser.add_argument("--result", help="path to the current result form")
    args = parser.parse_args(argv)

    targets: list[tuple[Path, tuple[str, ...]]] = []
    if args.profile is not None:
        targets.append((Path(args.profile), PART_NAMES))
    if args.result is not None:
        targets.append((Path(args.result), RESULT_PART_NAMES))
    if not targets:
        targets = [
            (ROOT / PROFILE_RELATIVE, PART_NAMES),
            (ROOT / RESULT_RELATIVE, RESULT_PART_NAMES),
        ]
    errors: list[str] = []
    try:
        for path, parts in targets:
            errors.extend(_check(path, args.base, parts))
    except UnreadableError as exc:
        print(f"profile gate: {exc}", file=sys.stderr)
        return 2
    for message in errors:
        print(f"profile gate: {message}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
