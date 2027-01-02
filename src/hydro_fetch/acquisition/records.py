"""The raw-store layout, its numbered retrieval record and the comparison of files with it.

Records live apart from the files they name. One archive is one numbered history, ``1, 2, 3``
and so on, holding retrieval records of units and accepted withdrawals together. A record names
every file of its unit: where it was fetched from, its mark, its length and digest, and the path
under the root where its bytes stand. Paths in a record are relative to the root.

The state of a file is the digest of its latest record or ``withdrawn``. A unit is published in
one order: every file is compared with its current state, the files are moved to their final
names, and the record is appended as the next entry. A change, a withdrawal or a return after a
withdrawal passes only with an accepted list of changes written under an earlier claim. Lists
are named by the digest of their content and never change.

Standard library plus the canonical JSON text; no science package and no transfer module.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from hydro_fetch.acquisition.claim import Claim, InvalidNameError, check_name, require, write_new
from hydro_fetch.failures import RetrievalError
from hydro_fetch.product.canonical import canonical_bytes

__all__ = [
    "WITHDRAWN",
    "Change",
    "ChangeList",
    "ChangeListError",
    "Comparison",
    "NumberTaken",
    "RecordFormError",
    "RetrievalRecord",
    "RetrievedFile",
    "SourceChanged",
    "StateChange",
    "UnitPublished",
    "Withdrawal",
    "append",
    "as_data",
    "clear_unit",
    "compare",
    "current_state",
    "current_states",
    "file_path",
    "held",
    "held_files",
    "history",
    "is_intact",
    "missing_files",
    "newest_number",
    "newest_record",
    "publish_unit",
    "read_change_list",
    "read_record",
    "remove_run_files",
    "withdraw",
]

_SCHEMA = 1
_RECORD_KEYS = frozenset({"schema", "kind", "archive", "unit", "claim", "run", "job", "kept", "previous", "files"})
_FILE_KEYS = frozenset(
    {"name", "address", "retrieved_at", "length", "sha256", "mark", "days", "area", "path", "change"}
)
_CHANGE_KEYS = frozenset({"number", "list"})
_WITHDRAWAL_KEYS = frozenset({"schema", "kind", "archive", "claim", "run", "name", "previous", "state", "list"})
_CHANGE_LIST_KEYS = frozenset({"archive", "claim", "changes"})
_STATE_CHANGE_KEYS = frozenset({"name", "number", "before", "after"})
_DIGEST_TEXT = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1 << 20
_NO_LINK_ERRNOS = frozenset({errno.EXDEV, errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK})

# Records never change, so a process reads each entry once and keeps it. An absent entry is never
# kept, so a later entry cannot be hidden.
_RECORD_CACHE: dict[Path, RetrievalRecord | Withdrawal] = {}

WITHDRAWN = "withdrawn"


class NumberTaken(Exception):  # noqa: N818
    """Another job already wrote the entry with the number asked for."""


class RecordFormError(ValueError):
    """A record is not an entry of the store's form."""


class ChangeListError(ValueError):
    """A list of changes is absent, does not match its digest, or is not the form the store writes."""


class SourceChanged(RetrievalError):  # noqa: N818
    """A file changed against the earlier records and no accepted list names that transition.

    ``digest`` is the digest of the list of changes that was written and ``path`` its file under
    ``changes/``. Nothing further is made in a run that meets it.
    """

    halts = True

    def __init__(self, digest: str, path: str | Path) -> None:
        self.digest = digest
        self.path = Path(path)
        super().__init__(f"the source changed; the list of changes is {digest} at {self.path}")


class UnitPublished(Exception):  # noqa: N818
    """A record of this unit already exists under this claim, so a second one is refused."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _expect_int(value: Any, where: str, *, minimum: int | None = None, allow_none: bool = False) -> None:
    if allow_none and value is None:
        return
    if not _is_int(value) or (minimum is not None and value < minimum):
        kinds = "null or an integer" if allow_none else "an integer"
        bound = f" of at least {minimum}" if minimum is not None else ""
        raise RecordFormError(f"{where} must be {kinds}{bound}, not {value!r}")


def _expect_text(value: Any, where: str, *, nonempty: bool = False, allow_none: bool = False) -> None:
    if allow_none and value is None:
        return
    if not isinstance(value, str) or (nonempty and not value):
        kinds = "null or a text" if allow_none else "a text"
        raise RecordFormError(f"{where} must be {kinds}, not {value!r}")


def _expect_name(value: Any, kind: str) -> None:
    try:
        check_name(value, kind)
    except InvalidNameError as exc:
        raise RecordFormError(str(exc)) from exc


def _expect_relative(value: Any, where: str) -> None:
    _expect_text(value, where, nonempty=True)
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise RecordFormError(f"{where} must be a relative path inside the store, not {value!r}")


def _expect_schema(value: Any, kind: str) -> None:
    if not _is_int(value) or value != _SCHEMA:
        raise RecordFormError(f"{kind} schema must be {_SCHEMA}, not {value!r}")


@dataclass(frozen=True)
class Change:
    """The accepted list of changes that lets a retrieval replace an earlier state of a file.

    ``number`` is the number of the earlier entry the file was compared with; ``list`` is the
    digest of the accepted list of changes.
    """

    number: int
    list: str

    def __post_init__(self) -> None:
        _expect_int(self.number, "change number", minimum=1)
        _expect_text(self.list, "change list digest", nonempty=True)


@dataclass(frozen=True)
class RetrievedFile:
    """One file of a unit, with its facts and its path relative to the store root.

    ``days`` is the tuple of day texts the coverage listing gave, ``area`` its area text, both as
    the caller passed them. ``mark`` is the listed text or None when the source gave none.
    ``change`` is None, or the earlier entry and the accepted list that allow its new digest.
    """

    name: str
    address: str
    retrieved_at: str
    length: int
    sha256: str
    mark: str | None
    days: tuple[str, ...]
    area: str
    path: str
    change: Change | None = None

    def __post_init__(self) -> None:
        _expect_text(self.name, "file name", nonempty=True)
        _expect_text(self.address, "file address", nonempty=True)
        _expect_text(self.retrieved_at, "retrieved_at", nonempty=True)
        _expect_int(self.length, "file length", minimum=0)
        _expect_text(self.sha256, "file sha256", nonempty=True)
        _expect_text(self.mark, "file mark", allow_none=True)
        days = self.days
        if isinstance(days, str) or not isinstance(days, list | tuple):
            raise RecordFormError(f"file days must be a list of day texts, not {days!r}")
        if not all(isinstance(day, str) for day in days):
            raise RecordFormError("file days must all be day texts")
        object.__setattr__(self, "days", tuple(days))
        _expect_text(self.area, "file area")
        _expect_relative(self.path, "file path")
        if self.change is not None and not isinstance(self.change, Change):
            raise RecordFormError(f"file change must be null or a change, not {self.change!r}")


@dataclass(frozen=True)
class RetrievalRecord:
    """One retrieval of one unit: every file it brought, on one claim of one run."""

    archive: str
    unit: str
    claim: int
    run: str
    job: str
    kept: bool
    previous: int | None
    files: tuple[RetrievedFile, ...]
    schema: int = _SCHEMA
    kind: str = "retrieval"

    def __post_init__(self) -> None:
        _expect_name(self.archive, "archive")
        _expect_name(self.unit, "unit")
        _expect_int(self.claim, "record claim", minimum=1)
        _expect_name(self.run, "run")
        _expect_text(self.job, "record job", nonempty=True)
        if not isinstance(self.kept, bool):
            raise RecordFormError(f"record kept must be true or false, not {self.kept!r}")
        _expect_int(self.previous, "record previous", minimum=1, allow_none=True)
        files = self.files
        if isinstance(files, RetrievedFile) or not isinstance(files, list | tuple):
            raise RecordFormError("record files must be a list of retrieved files")
        if not all(isinstance(item, RetrievedFile) for item in files):
            raise RecordFormError("record files must all be retrieved files")
        object.__setattr__(self, "files", tuple(files))
        _expect_schema(self.schema, "retrieval record")
        if self.kind != "retrieval":
            raise RecordFormError(f"retrieval record kind must be 'retrieval', not {self.kind!r}")


@dataclass(frozen=True)
class Withdrawal:
    """One accepted withdrawal of a file from an archive.

    ``previous`` is the number of the earlier entry that held the file, ``state`` the digest it
    had before the withdrawal, and ``list`` the digest of the accepted list of changes.
    """

    archive: str
    claim: int
    run: str
    name: str
    previous: int
    state: str
    list: str
    schema: int = _SCHEMA
    kind: str = "withdrawal"

    def __post_init__(self) -> None:
        _expect_name(self.archive, "archive")
        _expect_int(self.claim, "withdrawal claim", minimum=1)
        _expect_name(self.run, "run")
        _expect_text(self.name, "withdrawal name", nonempty=True)
        _expect_int(self.previous, "withdrawal previous", minimum=1)
        _expect_text(self.state, "withdrawal state before", nonempty=True)
        _expect_text(self.list, "withdrawal list digest", nonempty=True)
        _expect_schema(self.schema, "withdrawal record")
        if self.kind != "withdrawal":
            raise RecordFormError(f"withdrawal kind must be 'withdrawal', not {self.kind!r}")


def _file_to_obj(item: RetrievedFile) -> dict[str, Any]:
    return {
        "name": item.name,
        "address": item.address,
        "retrieved_at": item.retrieved_at,
        "length": item.length,
        "sha256": item.sha256,
        "mark": item.mark,
        "days": list(item.days),
        "area": item.area,
        "path": item.path,
        "change": None if item.change is None else {"number": item.change.number, "list": item.change.list},
    }


def as_data(entry: RetrievalRecord | Withdrawal) -> dict[str, Any]:
    """Return the plain data of a record, as its file holds it."""
    if isinstance(entry, RetrievalRecord):
        return {
            "schema": _SCHEMA,
            "kind": "retrieval",
            "archive": entry.archive,
            "unit": entry.unit,
            "claim": entry.claim,
            "run": entry.run,
            "job": entry.job,
            "kept": entry.kept,
            "previous": entry.previous,
            "files": [_file_to_obj(item) for item in entry.files],
        }
    if isinstance(entry, Withdrawal):
        return {
            "schema": _SCHEMA,
            "kind": "withdrawal",
            "archive": entry.archive,
            "claim": entry.claim,
            "run": entry.run,
            "name": entry.name,
            "previous": entry.previous,
            "state": entry.state,
            "list": entry.list,
        }
    raise TypeError(f"not a retrieval record or a withdrawal: {type(entry).__name__}")


def _exact(
    obj: dict[str, Any],
    keys: frozenset[str],
    where: str,
    error: type[ValueError] = RecordFormError,
) -> None:
    got = set(obj)
    if got == keys:
        return
    parts = []
    if keys - got:
        parts.append("missing " + ", ".join(sorted(keys - got)))
    if got - keys:
        parts.append("unknown " + ", ".join(sorted(got - keys)))
    raise error(f"{where} has " + " and ".join(parts))


def _file_from_obj(obj: Any) -> RetrievedFile:
    if not isinstance(obj, dict):
        raise RecordFormError("a file of a retrieval record must be an object")
    _exact(obj, _FILE_KEYS, "file")
    change_data = obj["change"]
    change = None
    if change_data is not None:
        if not isinstance(change_data, dict):
            raise RecordFormError("file change must be null or an object")
        _exact(change_data, _CHANGE_KEYS, "file change")
        change = Change(number=change_data["number"], list=change_data["list"])
    days = obj["days"]
    if not isinstance(days, list):
        raise RecordFormError("file days must be a list of day texts")
    return RetrievedFile(
        name=obj["name"],
        address=obj["address"],
        retrieved_at=obj["retrieved_at"],
        length=obj["length"],
        sha256=obj["sha256"],
        mark=obj["mark"],
        days=tuple(days),
        area=obj["area"],
        path=obj["path"],
        change=change,
    )


def _entry_from_obj(data: Any) -> RetrievalRecord | Withdrawal:
    if not isinstance(data, dict):
        raise RecordFormError("a record entry must be an object")
    kind = data.get("kind")
    if kind == "retrieval":
        _exact(data, _RECORD_KEYS, "retrieval record")
        files = data["files"]
        if not isinstance(files, list):
            raise RecordFormError("retrieval record files must be a list")
        return RetrievalRecord(
            archive=data["archive"],
            unit=data["unit"],
            claim=data["claim"],
            run=data["run"],
            job=data["job"],
            kept=data["kept"],
            previous=data["previous"],
            files=tuple(_file_from_obj(item) for item in files),
            schema=data["schema"],
            kind=data["kind"],
        )
    if kind == "withdrawal":
        _exact(data, _WITHDRAWAL_KEYS, "withdrawal record")
        return Withdrawal(
            archive=data["archive"],
            claim=data["claim"],
            run=data["run"],
            name=data["name"],
            previous=data["previous"],
            state=data["state"],
            list=data["list"],
            schema=data["schema"],
            kind=data["kind"],
        )
    raise RecordFormError(f"unknown record kind {kind!r}")


def _check_number(number: Any, where: str) -> None:
    if not _is_int(number) or number < 1:
        raise ValueError(f"{where} must be an integer of at least 1, not {number!r}")


def _record_path(root: str | Path, archive: str, number: int) -> Path:
    return Path(root) / "records" / archive / f"{number}.json"


def append(root: str | Path, archive: str, entry: RetrievalRecord | Withdrawal, number: int) -> Path:
    """Write ``entry`` as entry ``number`` of ``archive`` and return its path.

    The canonical JSON text is written under a temporary name and linked to the numbered name,
    so the entry is never seen half written. When another job took the number first,
    :class:`NumberTaken` is raised and nothing is written.
    """
    check_name(archive, "archive")
    _check_number(number, "record number")
    if not isinstance(entry, RetrievalRecord | Withdrawal):
        raise TypeError(f"not a retrieval record or a withdrawal: {type(entry).__name__}")
    if entry.archive != archive:
        raise ValueError(f"entry names archive {entry.archive!r}, not {archive!r}")
    path = _record_path(root, archive, number)
    try:
        write_new(path, canonical_bytes(as_data(entry)))
    except FileExistsError:
        raise NumberTaken(f"record {number} of archive {archive!r} already exists") from None
    return path


def read_record(root: str | Path, archive: str, number: int) -> RetrievalRecord | Withdrawal:
    """Read entry ``number`` of ``archive``, refusing one with unknown or missing fields.

    Records never change, so a successfully read entry is kept by its path for the life of the
    process and returned again without another read. An absent entry is never kept.
    """
    check_name(archive, "archive")
    _check_number(number, "record number")
    path = _record_path(root, archive, number)
    key = path.resolve()
    cached = _RECORD_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise RecordFormError(f"record {number} of archive {archive!r} cannot be read: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RecordFormError(f"record {number} of archive {archive!r} is not valid JSON: {exc}") from exc
    entry = _entry_from_obj(data)
    if entry.archive != archive:
        raise RecordFormError(f"record {number} of archive {archive!r} names archive {entry.archive!r}")
    _RECORD_CACHE[key] = entry
    return entry


def history(root: str | Path, archive: str, after: int = 0) -> list[RetrievalRecord | Withdrawal]:
    """Return the entries of ``archive`` after ``after``, in order, until one number is absent.

    The numbers are opened one after the other, so an old directory listing cannot hide an entry.
    """
    check_name(archive, "archive")
    if not _is_int(after) or after < 0:
        raise ValueError(f"after must be a non-negative integer, not {after!r}")
    entries: list[RetrievalRecord | Withdrawal] = []
    number = after + 1
    while True:
        try:
            entries.append(read_record(root, archive, number))
        except FileNotFoundError:
            break
        number += 1
    return entries


def newest_number(root: str | Path, archive: str, unit: str) -> int | None:
    """Return the number of the newest retrieval record of ``unit`` in ``archive``, or None."""
    check_name(unit, "unit")
    newest: int | None = None
    for number, entry in enumerate(history(root, archive), start=1):
        if isinstance(entry, RetrievalRecord) and entry.unit == unit:
            newest = number
    return newest


def newest_record(root: str | Path, archive: str, unit: str) -> RetrievalRecord | None:
    """Return the newest retrieval record of ``unit`` in ``archive``, or None.

    A unit is complete exactly when it has a record, whether or not its claim has ended.
    """
    number = newest_number(root, archive, unit)
    return None if number is None else read_record(root, archive, number)


def file_path(root: str | Path, file: RetrievedFile | str) -> Path:
    """Return the path of ``file`` under ``root``, refusing a path that leaves the store."""
    relative = file.path if isinstance(file, RetrievedFile) else file
    _expect_relative(relative, "file path")
    return Path(root) / relative


def missing_files(root: str | Path, record: RetrievalRecord) -> list[str]:
    """Name the files of ``record`` whose bytes are gone or have another length, in record order."""
    if not isinstance(record, RetrievalRecord):
        raise TypeError(f"not a retrieval record: {type(record).__name__}")
    missing: list[str] = []
    for item in record.files:
        path = file_path(root, item)
        try:
            if not path.is_file() or path.stat().st_size != item.length:
                missing.append(item.name)
        except OSError:
            missing.append(item.name)
    return missing


@dataclass(frozen=True)
class StateChange:
    """One file whose state differs from the state its earlier record gave.

    ``number`` is the entry the file was compared with, ``before`` its state there (a digest or
    ``withdrawn``) and ``after`` the state it would take.
    """

    name: str
    number: int
    before: str
    after: str

    def __post_init__(self) -> None:
        _expect_text(self.name, "change name", nonempty=True)
        _expect_int(self.number, "change number", minimum=1)
        _expect_text(self.before, "change state before", nonempty=True)
        _expect_text(self.after, "change state after", nonempty=True)


@dataclass(frozen=True)
class ChangeList:
    """A list of changes: the archive, the claim that wrote it, and one entry per transition."""

    archive: str
    claim: int
    changes: tuple[StateChange, ...]

    def __post_init__(self) -> None:
        _expect_name(self.archive, "archive")
        _expect_int(self.claim, "change list claim", minimum=1)
        changes = self.changes
        if isinstance(changes, StateChange) or not isinstance(changes, list | tuple):
            raise RecordFormError("change list changes must be a list of state changes")
        if not all(isinstance(item, StateChange) for item in changes):
            raise RecordFormError("change list changes must all be state changes")
        object.__setattr__(self, "changes", tuple(changes))


@dataclass(frozen=True)
class Comparison:
    """What comparing a unit's files with an archive's records found.

    ``last`` is the number of the last entry read, ``entries`` the entries read, ``transitions``
    the changes found, and ``accepted`` the digest of the accepted list that names each
    transition, in the same order.
    """

    last: int
    entries: tuple[RetrievalRecord | Withdrawal, ...]
    transitions: tuple[StateChange, ...]
    accepted: tuple[str, ...]


def _expect_digest_text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _DIGEST_TEXT.fullmatch(value):
        raise ChangeListError(f"{where} must be 64 lower-case hex digits, not {value!r}")
    return value


def _change_list_path(root: str | Path, digest: str) -> Path:
    return Path(root) / "changes" / f"{_expect_digest_text(digest, 'change list digest')}.json"


def _change_list_to_obj(changes: ChangeList) -> dict[str, Any]:
    return {
        "archive": changes.archive,
        "claim": changes.claim,
        "changes": [
            {"name": item.name, "number": item.number, "before": item.before, "after": item.after}
            for item in changes.changes
        ],
    }


def _change_list_from_obj(data: Any) -> ChangeList:
    if not isinstance(data, dict):
        raise ChangeListError("a change list must be an object")
    _exact(data, _CHANGE_LIST_KEYS, "change list", ChangeListError)
    raw_changes = data["changes"]
    if not isinstance(raw_changes, list):
        raise ChangeListError("change list changes must be a list")
    changes: list[StateChange] = []
    for entry in raw_changes:
        if not isinstance(entry, dict):
            raise ChangeListError("a change entry must be an object")
        _exact(entry, _STATE_CHANGE_KEYS, "change entry", ChangeListError)
        try:
            changes.append(
                StateChange(
                    name=entry["name"],
                    number=entry["number"],
                    before=entry["before"],
                    after=entry["after"],
                )
            )
        except RecordFormError as exc:
            raise ChangeListError(str(exc)) from exc
    try:
        return ChangeList(archive=data["archive"], claim=data["claim"], changes=tuple(changes))
    except RecordFormError as exc:
        raise ChangeListError(str(exc)) from exc


def read_change_list(root: str | Path, digest: str) -> ChangeList:
    """Read the list of changes named by ``digest`` from ``changes/``.

    The content must hash to ``digest`` and hold the archive, the claim that wrote it and one
    entry per changed file. A missing, damaged or malformed list is refused.
    """
    path = _change_list_path(root, digest)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise ChangeListError(f"there is no list of changes {digest} in {path.parent}") from None
    except OSError as exc:
        raise ChangeListError(f"the list of changes {digest} cannot be read: {exc}") from exc
    got = hashlib.sha256(raw).hexdigest()
    if got != digest:
        raise ChangeListError(f"the list of changes {digest} has content digest {got}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ChangeListError(f"the list of changes {digest} is not valid JSON: {exc}") from exc
    return _change_list_from_obj(data)


def _write_change_list(root: str | Path, changes: ChangeList) -> tuple[str, Path]:
    data = canonical_bytes(_change_list_to_obj(changes))
    digest = hashlib.sha256(data).hexdigest()
    path = _change_list_path(root, digest)
    with contextlib.suppress(FileExistsError):
        write_new(path, data)
    return digest, path


def _states_from(entries: Iterable[RetrievalRecord | Withdrawal]) -> dict[str, tuple[int, str]]:
    states: dict[str, tuple[int, str]] = {}
    for number, entry in enumerate(entries, start=1):
        if isinstance(entry, RetrievalRecord):
            for item in entry.files:
                states[item.name] = (number, item.sha256)
        else:
            states[entry.name] = (number, WITHDRAWN)
    return states


def current_states(root: str | Path, archive: str) -> dict[str, tuple[int, str]]:
    """Return ``name -> (entry number, state)`` of every file of ``archive``.

    The state is a digest, or ``withdrawn`` when the highest entry naming the file is a
    withdrawal, whichever unit or job wrote that entry.
    """
    check_name(archive, "archive")
    return _states_from(history(root, archive))


def current_state(root: str | Path, archive: str, name: str) -> tuple[int, str] | None:
    """Return ``(entry number, state)`` of ``name`` in ``archive``, or None when never recorded."""
    return current_states(root, archive).get(name)


def _file_transitions(
    files: Iterable[RetrievedFile],
    states: dict[str, tuple[int, str]],
) -> list[StateChange]:
    transitions: list[StateChange] = []
    for item in files:
        current = states.get(item.name)
        if current is None:
            continue
        number, before = current
        if before == item.sha256:
            continue
        transitions.append(StateChange(name=item.name, number=number, before=before, after=item.sha256))
    return transitions


def _read_accepted(root: str | Path, accepted: Iterable[str]) -> list[tuple[str, ChangeList]]:
    result: list[tuple[str, ChangeList]] = []
    for digest in accepted:
        result.append((digest, read_change_list(root, digest)))
    return result


def _matched_digest(
    accepted: list[tuple[str, ChangeList]],
    archive: str,
    claim: Claim,
    transition: StateChange,
) -> str | None:
    for digest, changes in accepted:
        if changes.archive != archive or changes.claim >= claim.number:
            continue
        for entry in changes.changes:
            if (
                entry.name == transition.name
                and entry.number == transition.number
                and entry.before == transition.before
                and entry.after == transition.after
            ):
                return digest
    return None


def _require_accepted(
    claim: Claim,
    archive: str,
    transitions: list[StateChange],
    accepted: list[tuple[str, ChangeList]],
) -> list[str]:
    matched: list[str] = []
    missing = False
    for transition in transitions:
        digest = _matched_digest(accepted, archive, claim, transition)
        if digest is None:
            missing = True
        else:
            matched.append(digest)
    if missing:
        digest, path = _write_change_list(
            claim.root,
            ChangeList(archive=archive, claim=claim.number, changes=tuple(transitions)),
        )
        raise SourceChanged(digest, path)
    return matched


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def is_intact(path: Path, length: int, sha256: str) -> bool:
    """Whether ``path`` is a file with this length and digest."""
    try:
        if not path.is_file() or path.stat().st_size != length:
            return False
        return _hash_file(path) == sha256
    except OSError:
        return False


def held_files(root: str | Path, archive: str, marks: Mapping[str, str | None]) -> dict[str, RetrievedFile]:
    """Return, by name, each held file of ``marks`` that the archive's record still describes by its mark.

    A file is held only when the current state of its name is a digest, the mark recorded with that
    state equals the given one and is not null, and the bytes at its recorded path still have the
    recorded length and digest. The history is read once for all names. Equal marks at two archives
    never meet, because the archive is part of the question.
    """
    check_name(archive, "archive")
    wanted = {name: mark for name, mark in marks.items() if name and mark is not None}
    if not wanted:
        return {}
    holders: dict[str, RetrievedFile] = {}
    for entry in history(root, archive):
        if isinstance(entry, RetrievalRecord):
            holders.update((item.name, item) for item in entry.files if item.name in wanted)
        else:
            holders.pop(entry.name, None)
    return {
        name: item
        for name, item in holders.items()
        if item.mark == wanted[name] and is_intact(Path(root) / item.path, item.length, item.sha256)
    }


def held(root: str | Path, archive: str, name: str, mark: str | None) -> RetrievedFile | None:
    """Return the file of ``name`` when :func:`held_files` holds it by ``mark``, or None."""
    return held_files(root, archive, {name: mark}).get(name)


def compare(
    claim: Claim,
    archive: str,
    files: Iterable[RetrievedFile],
    accepted: Iterable[str] = (),
) -> Comparison:
    """Compare every file with the current state recorded in ``archive``.

    A changed digest, a withdrawal or a return after a withdrawal is a transition. When any
    transition is not named by an accepted list written under an earlier claim, the list of
    changes is written under ``changes/{digest}.json`` and :class:`SourceChanged` raised with its
    digest and path. Nothing else is written.
    """
    require(claim)
    check_name(archive, "archive")
    items = list(files)
    for item in items:
        if not isinstance(item, RetrievedFile):
            raise TypeError(f"not a retrieved file: {type(item).__name__}")
    accepted_lists = _read_accepted(claim.root, accepted)
    entries = history(claim.root, archive)
    transitions = _file_transitions(items, _states_from(entries))
    matched = _require_accepted(claim, archive, transitions, accepted_lists)
    return Comparison(
        last=len(entries),
        entries=tuple(entries),
        transitions=tuple(transitions),
        accepted=tuple(matched),
    )


def _final_relative(run: str, item: RetrievedFile, *, keep: bool) -> str:
    if keep:
        return f"files/{item.sha256[:2]}/{item.sha256}-{item.name}"
    return f"runs/{run}/files/{item.sha256}-{item.name}"


def _is_new_download(relative: str, run: str) -> bool:
    parts = Path(relative).parts
    return len(parts) >= 4 and parts[0] == "runs" and parts[1] == run and parts[2] == "incoming"


def _link_or_copy(source: Path, final: Path) -> None:
    """Give ``final`` the bytes of ``source`` by hard link or, where that fails, by a copy."""
    temp = final.parent / f".{final.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    try:
        try:
            os.link(source, temp)
        except OSError as exc:
            if exc.errno not in _NO_LINK_ERRNOS:
                raise
            shutil.copyfile(source, temp)
        os.replace(temp, final)
    finally:
        temp.unlink(missing_ok=True)


def _place(root: Path, run: str, source_rel: str, final_rel: str, *, length: int, sha256: str) -> None:
    """Put the file of ``source_rel`` at ``final_rel`` without touching an earlier record's bytes.

    A new download under this claim's own ``runs/{run}/incoming/`` is moved to ``final_rel``; a
    file named by an earlier record stays where it is and is hard-linked or copied. When intact
    bytes are already at ``final_rel`` they are kept and a new download is removed.
    """
    source = root / source_rel
    final = root / final_rel
    fresh = _is_new_download(source_rel, run)
    if is_intact(final, length, sha256):
        if fresh and source != final:
            source.unlink(missing_ok=True)
        return
    final.parent.mkdir(parents=True, exist_ok=True)
    if fresh:
        try:
            os.replace(source, final)
        except FileNotFoundError:
            if is_intact(final, length, sha256):
                return
            raise
        return
    _link_or_copy(source, final)


def _refuse_second_record(
    entries: Iterable[RetrievalRecord | Withdrawal],
    unit: str,
    claim: Claim,
) -> None:
    for entry in entries:
        if isinstance(entry, RetrievalRecord) and entry.unit == unit and entry.claim == claim.number:
            raise UnitPublished(f"unit {unit!r} already has a record on claim {claim.number}")


def _previous_number(entries: Iterable[RetrievalRecord | Withdrawal], unit: str) -> int | None:
    previous: int | None = None
    for number, entry in enumerate(entries, start=1):
        if isinstance(entry, RetrievalRecord) and entry.unit == unit:
            previous = number
    return previous


def _accepted_changes(comparison: Comparison) -> dict[str, Change]:
    return {
        transition.name: Change(number=transition.number, list=digest)
        for transition, digest in zip(comparison.transitions, comparison.accepted, strict=True)
    }


def publish_unit(
    claim: Claim,
    archive: str,
    unit: str,
    files: Iterable[RetrievedFile],
    *,
    job: str,
    keep: bool,
    accepted: Iterable[str] = (),
) -> RetrievalRecord:
    """Publish one unit: compare, move its files to their final names, then append its record.

    Each file's ``path`` is where its bytes stand now (a relative path inside the store). After
    the move it stands under ``files/{digest[:2]}/{digest}-{name}`` when ``keep`` is true, or
    under ``runs/{run}/files/{digest}-{name}`` otherwise, and the record names that path. An
    intact file already at its final name is kept and the new copy removed; damaged bytes are
    replaced. The record is appended as the next number after the last entry compared; when
    another job took that number, the new entries are read and the files compared again. A
    transition passes only with an accepted list written under an earlier claim. A second record
    for one unit under one claim is refused.
    """
    if not isinstance(claim, Claim):
        raise TypeError(f"not a claim: {type(claim).__name__}")
    require(claim)
    check_name(archive, "archive")
    check_name(unit, "unit")
    root = claim.root
    items = list(files)
    for item in items:
        if not isinstance(item, RetrievedFile):
            raise TypeError(f"not a retrieved file: {type(item).__name__}")
    planned = [replace(item, path=_final_relative(claim.run, item, keep=keep)) for item in items]
    RetrievalRecord(
        archive=archive,
        unit=unit,
        claim=claim.number,
        run=claim.run,
        job=job,
        kept=keep,
        previous=None,
        files=tuple(planned),
    )
    accepted_digests = tuple(accepted)

    comparison = compare(claim, archive, items, accepted_digests)
    _refuse_second_record(comparison.entries, unit, claim)
    allowed = _accepted_changes(comparison)

    for item, final in zip(items, planned, strict=True):
        _place(root, claim.run, item.path, final.path, length=item.length, sha256=item.sha256)

    entries = list(comparison.entries)
    while True:
        record_files = tuple(replace(final, change=allowed.get(final.name)) for final in planned)
        record = RetrievalRecord(
            archive=archive,
            unit=unit,
            claim=claim.number,
            run=claim.run,
            job=job,
            kept=keep,
            previous=_previous_number(entries, unit),
            files=record_files,
        )
        require(claim)
        try:
            append(root, archive, record, len(entries) + 1)
            return record
        except NumberTaken:
            new = history(root, archive, after=len(entries))
            entries.extend(new)
            _refuse_second_record(entries, unit, claim)
            entries_states = _states_from(entries)
            transitions = _file_transitions(items, entries_states)
            matched = _require_accepted(claim, archive, transitions, _read_accepted(root, accepted_digests))
            allowed = {
                transition.name: Change(number=transition.number, list=digest)
                for transition, digest in zip(transitions, matched, strict=True)
            }


def withdraw(
    claim: Claim,
    archive: str,
    names: Iterable[str],
    accepted: Iterable[str] = (),
) -> list[Withdrawal]:
    """Withdraw the files a source no longer has, each with an accepted list of changes.

    Every name whose current state is a digest is a transition to ``withdrawn``. When any
    transition is not named by an accepted list written under an earlier claim, the list of
    changes is written and :class:`SourceChanged` raised, and no withdrawal is appended. For each
    accepted one a withdrawal is appended that names the file, its state before and the list. A
    file already withdrawn, or one never recorded, needs nothing.
    """
    if not isinstance(claim, Claim):
        raise TypeError(f"not a claim: {type(claim).__name__}")
    require(claim)
    check_name(archive, "archive")
    root = claim.root
    pending = list(dict.fromkeys(names))
    for name in pending:
        if not isinstance(name, str) or not name:
            raise ValueError(f"a file name must be a non-empty text, not {name!r}")
    accepted_digests = tuple(accepted)
    accepted_lists = _read_accepted(root, accepted_digests)
    written: list[Withdrawal] = []
    while pending:
        entries = history(root, archive)
        states = _states_from(entries)
        transitions: list[StateChange] = []
        for name in pending:
            current = states.get(name)
            if current is None:
                continue
            number, state = current
            if state == WITHDRAWN:
                continue
            transitions.append(StateChange(name=name, number=number, before=state, after=WITHDRAWN))
        if not transitions:
            return written
        matched = _require_accepted(claim, archive, transitions, accepted_lists)
        transition = transitions[0]
        withdrawal = Withdrawal(
            archive=archive,
            claim=claim.number,
            run=claim.run,
            name=transition.name,
            previous=transition.number,
            state=transition.before,
            list=matched[0],
        )
        require(claim)
        try:
            append(root, archive, withdrawal, len(entries) + 1)
        except NumberTaken:
            continue
        written.append(withdrawal)
        pending.remove(transition.name)
    return written


def clear_unit(claim: Claim, archive: str, unit: str, names: Iterable[str]) -> Path:
    """Remove what an interrupted try of ``unit`` left without a record, and return its empty folder.

    The folder is ``runs/{run}/incoming/{archive}/{unit}``, where the new downloads of the unit go.
    Every whole or unfinished file in it that no record names is removed, and so is every file of
    ``names`` that an interrupted move left in ``runs/{run}/files``; a file named by a record stays.
    """
    if not isinstance(claim, Claim):
        raise TypeError(f"not a claim: {type(claim).__name__}")
    require(claim)
    root = claim.root
    folder = root / "runs" / claim.run / "incoming" / check_name(archive, "archive") / check_name(unit, "unit")
    recorded: set[str] = set()
    archives = root / "records"
    if archives.is_dir():
        for archive_dir in sorted(archives.iterdir()):
            if archive_dir.is_dir():
                recorded.update(
                    item.path
                    for entry in history(root, archive_dir.name)
                    if isinstance(entry, RetrievalRecord)
                    for item in entry.files
                )
    with contextlib.suppress(FileNotFoundError):
        for path in sorted(folder.rglob("*"), key=lambda found: len(found.parts), reverse=True):
            if path.relative_to(root).as_posix() in recorded:
                continue
            if path.is_dir():
                with contextlib.suppress(OSError):
                    path.rmdir()
            else:
                path.unlink()
        if folder.relative_to(root).as_posix() not in recorded:
            with contextlib.suppress(OSError):
                folder.rmdir()
    folder.mkdir(parents=True, exist_ok=True)
    wanted = set(names)
    placed = root / "runs" / claim.run / "files"
    if placed.is_dir():
        for path in placed.rglob("*"):
            if not path.is_file():
                continue
            if path.relative_to(root).as_posix() in recorded:
                continue
            if path.relative_to(placed).as_posix().partition("-")[2] in wanted:
                path.unlink()
    return folder


def remove_run_files(claim: Claim) -> None:
    """Remove the folder of ``claim``'s own run, and nothing else."""
    if not isinstance(claim, Claim):
        raise TypeError(f"not a claim: {type(claim).__name__}")
    require(claim)
    path = claim.root / "runs" / claim.run
    with contextlib.suppress(FileNotFoundError):
        shutil.rmtree(path)
