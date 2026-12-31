"""The divergence ledger: its frozen rows, its version and the options that lag behind it.

``src/hydro_fetch/equivalence/divergence_ledger.toml`` holds one ``[[row]]`` per departure from
the legacy code. The version of the ledger is the first 16 digits of the SHA-256 digest of the
file, prefixed ``sha256:``, so it changes with every edit. An older version is found among the
commits that touched the file.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.product.options import Registry

__all__ = [
    "LEDGER_PATH",
    "ROW_FIELDS",
    "Ledger",
    "LedgerError",
    "Restamp",
    "Row",
    "lagging_options",
    "load",
    "parse",
    "version_of",
]

LEDGER_PATH = Path(__file__).with_name("divergence_ledger.toml")
ROOT = Path(__file__).resolve().parents[3]
DIGEST_PREFIX = "sha256:"

REQUIRED_TEXT_FIELDS = (
    "pair_id",
    "pre_refactor_location",
    "current_side_location",
    "current_side_ast_digest",
    "pre_refactor_ast_digest",
    "departure",
    "reason",
    "assumption_set",
    "measured_consequence",
    "date",
)
OPTIONAL_TEXT_FIELDS = ("snapshot_path", "superseded_by", "retired_in", "final_digest", "licence")
ROW_FIELDS = (*REQUIRED_TEXT_FIELDS, *OPTIONAL_TEXT_FIELDS, "restamps")
RESTAMP_FIELDS = ("digest", "reason", "date")
UNMEASURED = "unmeasured"


class LedgerError(ValueError):
    """A ledger file or one of its rows does not meet the schema."""


@dataclass(frozen=True)
class Restamp:
    """One appended re-stamp of a row's current-side digest, with its stated reason."""

    digest: str
    reason: str
    date: str | None = None


@dataclass(frozen=True)
class Row:
    """One departure from the legacy code: a frozen row of the ledger."""

    pair_id: str
    pre_refactor_location: str
    current_side_location: str
    current_side_ast_digest: str
    pre_refactor_ast_digest: str
    departure: str
    reason: str
    assumption_set: str
    measured_consequence: str
    date: str
    snapshot_path: str | None = None
    superseded_by: str | None = None
    retired_in: str | None = None
    final_digest: str | None = None
    restamps: tuple[Restamp, ...] = ()
    licence: str | None = None

    def as_text(self) -> str:
        """Return the row as TOML text, with every set field in its written order."""
        lines = ["[[row]]"]
        for name in (*REQUIRED_TEXT_FIELDS, *OPTIONAL_TEXT_FIELDS):
            value = getattr(self, name)
            if value is not None:
                lines.append(f"{name} = {json.dumps(value, ensure_ascii=False)}")
        for restamp in self.restamps:
            lines.append("")
            lines.append("[[row.restamps]]")
            lines.append(f"digest = {json.dumps(restamp.digest, ensure_ascii=False)}")
            lines.append(f"reason = {json.dumps(restamp.reason, ensure_ascii=False)}")
            if restamp.date is not None:
                lines.append(f"date = {json.dumps(restamp.date, ensure_ascii=False)}")
        return "\n".join(lines)


@dataclass(frozen=True)
class Ledger:
    """A parsed ledger, its raw bytes, and the history it can look a version up in."""

    rows: tuple[Row, ...]
    data: bytes
    path: Path = LEDGER_PATH
    root: Path = ROOT

    @property
    def version(self) -> str:
        return version_of(self.data)

    @property
    def unmeasured(self) -> int:
        return sum(1 for row in self.rows if row.measured_consequence == UNMEASURED)

    def rows_for(self, pair_id: str) -> tuple[Row, ...]:
        return tuple(row for row in self.rows if row.pair_id == pair_id)

    def at_version(self, version: str) -> Ledger:
        """Return the ledger of `version`: this one, or the one found in the git history."""
        if version == self.version:
            return self
        relative = _relative(self.root, self.path)
        history = _git_log(self.root, relative)
        if not history:
            raise LedgerError(f"cannot find ledger version {version}: no git history for {relative}")
        for sha in history:
            blob = _git_show(self.root, f"{sha}:{relative}")
            if blob is not None and version_of(blob) == version:
                return parse(blob, path=self.path, root=self.root)
        raise LedgerError(f"ledger version {version} is not in the history of {relative}")


def version_of(data: bytes) -> str:
    """Return the version of the ledger whose file bytes are `data`."""
    return DIGEST_PREFIX + hashlib.sha256(data).hexdigest()[:16]


def _root_for(path: Path) -> Path:
    resolved = path.resolve()
    for parent in resolved.parents:
        if (parent / ".git").exists():
            return parent
    return ROOT if resolved == LEDGER_PATH.resolve() else resolved.parent


def _relative(root: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path.resolve())


def _git_log(root: Path, relative: str) -> list[str] | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "log", "--format=%H", "--", relative],
            capture_output=True,
            check=False,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


def _git_show(root: Path, spec: str) -> bytes | None:
    try:
        done = subprocess.run(["git", "-C", str(root), "show", spec], capture_output=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _text_field(raw: Mapping[str, Any], name: str, entry: str, *, required: bool) -> str | None:
    if name not in raw:
        if required:
            raise LedgerError(f"{entry}: field {name!r} is missing or empty")
        return None
    value = raw[name]
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{entry}: field {name!r} is missing or empty")
    return value


def _restamps(raw: Any, entry: str) -> tuple[Restamp, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise LedgerError(f"{entry}: field 'restamps' must be a list of tables")
    out = []
    for index, item in enumerate(raw, 1):
        label = f"{entry}.restamps[{index}]"
        if not isinstance(item, Mapping):
            raise LedgerError(f"{label}: expected a table")
        unknown = sorted(set(item) - set(RESTAMP_FIELDS))
        if unknown:
            raise LedgerError(f"{label}: unknown field(s) {', '.join(unknown)}")
        digest = _text_field(item, "digest", label, required=True)
        reason = _text_field(item, "reason", label, required=True)
        date = _text_field(item, "date", label, required=False)
        if digest is None or reason is None:
            raise LedgerError(f"{label}: field 'digest' or 'reason' is missing or empty")
        out.append(Restamp(digest=digest, reason=reason, date=date))
    return tuple(out)


def _row(raw: Any, index: int) -> Row:
    entry = f"row {index}"
    if not isinstance(raw, Mapping):
        raise LedgerError(f"{entry}: expected a table")
    unknown = sorted(set(raw) - set(ROW_FIELDS))
    if unknown:
        raise LedgerError(f"{entry}: unknown field(s) {', '.join(unknown)}")
    values: dict[str, Any] = {}
    for name in REQUIRED_TEXT_FIELDS:
        values[name] = _text_field(raw, name, entry, required=True)
    for name in OPTIONAL_TEXT_FIELDS:
        values[name] = _text_field(raw, name, entry, required=False)
    values["restamps"] = _restamps(raw.get("restamps"), entry)
    return Row(**values)


def parse(data: bytes | str, *, path: Path | None = None, root: Path | None = None) -> Ledger:
    """Parse the ledger whose bytes or text are `data` into frozen rows."""
    raw_bytes = data.encode("utf-8") if isinstance(data, str) else data
    try:
        document = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise LedgerError(f"ledger: cannot parse: {exc}") from exc
    unknown = sorted(set(document) - {"row"})
    if unknown:
        raise LedgerError(f"ledger: unknown top-level field(s) {', '.join(unknown)}")
    raw_rows = document.get("row", [])
    if not isinstance(raw_rows, list):
        raise LedgerError("ledger: 'row' must be an array of tables")
    rows = tuple(_row(raw, index) for index, raw in enumerate(raw_rows, 1))
    seen: dict[tuple[str, str], int] = {}
    for index, row in enumerate(rows, 1):
        key = (row.pair_id, row.departure)
        if key in seen:
            raise LedgerError(
                f"row {index}: duplicate row for pair_id {row.pair_id!r} and departure"
                f" {row.departure!r} (field 'departure'); first at row {seen[key]}"
            )
        seen[key] = index
    ledger_path = LEDGER_PATH if path is None else Path(path)
    ledger_root = _root_for(ledger_path) if root is None else Path(root)
    return Ledger(rows=rows, data=raw_bytes, path=ledger_path, root=ledger_root)


def load(path: str | Path | None = None, *, root: str | Path | None = None) -> Ledger:
    """Read the ledger at `path` (the committed ledger by default)."""
    ledger_path = LEDGER_PATH if path is None else Path(path)
    try:
        data = ledger_path.read_bytes()
    except OSError as exc:
        raise LedgerError(f"{ledger_path}: cannot read: {exc}") from exc
    return parse(data, path=ledger_path, root=None if root is None else Path(root))


def lagging_options(registry: Registry, ledger: Ledger) -> tuple[str, ...]:
    """Name every preserved option whose settled ledger settings lag behind the ledger.

    A preserved option is a registered option that has the setting ``pair_id``. It lags when its
    settled ``ledger_version`` is not the version of `ledger`, or when either setting's relation
    is not ``not_compared``.
    """
    lagging: list[str] = []
    for decision_name, decision in registry.decisions.items():
        for option_name, option in decision.options.items():
            pair_id = option.settings.get("pair_id")
            if pair_id is None:
                continue
            version = option.settings.get("ledger_version")
            ok = (
                pair_id.relation == "not_compared"
                and version is not None
                and version.relation == "not_compared"
                and not version.contested
                and version.default == ledger.version
            )
            if not ok:
                lagging.append(f"{decision_name}={option_name}")
    return tuple(lagging)
