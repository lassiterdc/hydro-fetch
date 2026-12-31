"""Stored reference values: capture, check, load and compare the values beside the tests.

A stored value lives under ``tests/equivalence/reference_values/{legacy path}/{first}-{last}``:
``{case}.old.npz`` is the result of the unedited text in the old environment and
``{case}.today.npz`` is the result of the text the test runs in the locked environment. Each
archive has a ``.json`` record beside it holding the five digests (texts, prepare, picker, case,
environment), the environment identity, the source item, the labelled digest of the archive, and
the error text for an unverified record that holds no value.

``capture_old`` and ``capture_today`` run the declaration's text twice in two separate processes
and write only when both runs agree. A text that cannot run in the old environment gets an
unverified record with the error and no value.

``status`` and ``check`` name any record that is missing, damaged or outdated. An old record is
valid when its archive, unedited text, prepare, picker and case still match and its environment
matches ``old-lock.txt``; a today record must match all five current digests and the locked test
environment. ``compare_old`` classifies each output of old against today as identical, different
in numbers only, or structurally different. ``oracle_unstable`` reads only a valid today record.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import multiprocessing
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from hydro_fetch.equivalence import compare, environment, lift_runner, rulings, value_codec
from hydro_fetch.equivalence.corpus_record import RECORDS, Clean, Findings, Item, Result, parse_key
from hydro_fetch.equivalence.environment import Identity
from hydro_fetch.equivalence.lift_runner import Declaration, Digests

RECORDS_DIR = f"{RECORDS}/reference_values"
SIDES = ("old", "today")
DIGEST_FIELDS = ("texts", "prepare", "picker", "case", "environment")
IDENTITY_FIELDS = ("lock_digest", "python_version", "machine", "settings_digest")
IDENTICAL = "identical"
NUMBERS = "numbers"
DIFFERENT = "different"
_RECORD_FIELDS = ("archive", "digests", "error", "identity", "source")
_RENEW_CHILD_VARIABLE = "HYDRO_FETCH_EQUIVALENCE_RENEW_CHILD"
_IDENTITY_LABELS = {
    "lock_digest": "lock digest",
    "python_version": "python version",
    "machine": "machine type",
    "settings_digest": "settings digest",
}


class ReferenceValueError(ValueError):
    """A reference value that cannot be captured, read or verified."""


@dataclass(frozen=True)
class Stored:
    """One record read from disk, with its outputs when it holds a value."""

    item: str
    case: str
    side: str
    digests: Digests
    identity: Identity
    source: str
    archive: str | None
    error: str | None
    outputs: Mapping[str, Any] | None
    path: Path

    @property
    def unverified(self) -> bool:
        """True for a record that marks a text which could not run in the old environment."""
        return self.error is not None

    def agrees(self, outputs: Mapping[str, Any]) -> bool:
        """True when the stored outputs equal ``outputs`` exactly; an unverified record agrees with nothing."""
        if self.outputs is None:
            return False
        return _same_values(self.outputs, outputs)


@dataclass(frozen=True)
class Status:
    """What the check of one record found."""

    key: str
    record: Stored | None
    problems: tuple[str, ...]

    @property
    def valid(self) -> bool:
        """True when the record exists, is undamaged and matches the current digests and environment."""
        return self.record is not None and not self.problems

    @property
    def usable(self) -> bool:
        """True when the record is valid and holds a value rather than the unverified mark."""
        return self.valid and self.record is not None and not self.record.unverified


@dataclass(frozen=True)
class Expected:
    """One record the check expects to find for a declared test.

    ``runner`` names the run function of a shell item (``lift_runner.run_script``); None runs the
    Python text with ``lift_runner.run_lift``.
    """

    declaration: Declaration
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    case: str
    side: str
    runner: Callable[..., lift_runner.OldSide] | None = None


class _AnyNumbers:
    """A licence admitting every compared number, to separate numeric differences from structural ones."""

    def admits(self, reference: Any, value: Any) -> bool:
        return True


def _item(item: str | Item) -> Item:
    if isinstance(item, Item):
        return item
    try:
        return parse_key(item)
    except ValueError as error:
        raise ReferenceValueError(str(error)) from error


def _check_side(side: str) -> None:
    if side not in SIDES:
        raise ReferenceValueError(f"unknown side {side!r}; choose one of {', '.join(SIDES)}")


def _check_case(case: str) -> None:
    if not isinstance(case, str) or not case or case in {".", ".."} or any(sep in case for sep in ("/", "\\")):
        raise ReferenceValueError(f"invalid case name {case!r}")


def record_path(root: Path, item: str | Item, case: str, side: str) -> Path:
    """The ``.json`` record of one case and side of one legacy item."""
    parsed = _item(item)
    _check_side(side)
    _check_case(case)
    return root / RECORDS_DIR / parsed.path / f"{parsed.first}-{parsed.last}" / f"{case}.{side}.json"


def archive_path(root: Path, item: str | Item, case: str, side: str) -> Path:
    """The ``.npz`` archive of one case and side of one legacy item."""
    return record_path(root, item, case, side).with_suffix(".npz")


def capture_old(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str | None = None,
    *,
    runner: Callable[..., lift_runner.OldSide] = lift_runner.run_lift,
) -> Stored:
    """Capture the unedited text in the old environment; a text that cannot run is marked unverified."""
    return capture(root, declaration, picker, case, "old", runner=runner)


def capture_today(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str | None = None,
    *,
    runner: Callable[..., lift_runner.OldSide] = lift_runner.run_lift,
) -> Stored:
    """Capture the text the test runs in the locked test environment."""
    return capture(root, declaration, picker, case, "today", runner=runner)


def _environment_name(side: str) -> str:
    return "old" if side == "old" else "test"


def _require_environment(side: str) -> None:
    name = _environment_name(side)
    current = environment.current_name()
    if current != name:
        raise ReferenceValueError(f"capture {side} must run in the {name} environment; this process is in {current}")
    mismatches = environment.compare(name)
    if mismatches:
        detail = "; ".join(str(mismatch) for mismatch in mismatches)
        raise ReferenceValueError(f"the running interpreter does not match the {name} lock: {detail}")


@contextlib.contextmanager
def _calculation_settings(name: str) -> Iterator[None]:
    import dask
    import xarray as xr

    settings = environment.read_settings()
    chosen = settings.calculation_for(name)
    xarray_settings = dict(chosen.get("xarray", {}))
    dask_settings = dict(chosen.get("dask", {}))
    with contextlib.ExitStack() as stack:
        stack.enter_context(xr.set_options(**xarray_settings))
        if dask_settings:
            stack.enter_context(dask.config.set(dask_settings))
        observed = {
            "xarray": {key: xr.get_options()[key] for key in xarray_settings},
            "dask": {key: dask.config.get(key) for key in dask_settings},
        }
        mismatches = environment.compare_calculation(settings, observed, name)
        if mismatches:
            detail = "; ".join(str(mismatch) for mismatch in mismatches)
            raise ReferenceValueError(f"the calculation settings of {name} did not read back: {detail}")
        yield


def _clean_error(error: Exception) -> str:
    message = f"{type(error).__name__}: {error}"
    root = str(Path(tempfile.gettempdir())).rstrip("/\\")
    if root:
        message = re.sub(re.escape(root) + r"[/\\]tmp[^/\\'\"\s]+", "<temporary folder>", message)
    return message


def _two_runs(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case_name: str,
    side: str,
    runner: Callable[..., lift_runner.OldSide],
) -> tuple[str, Any, Digests | None]:
    """Run one case twice in two processes; return its agreed value or its failed-text error."""
    unedited = side == "old"
    first = _one_process(root, declaration, picker, case_name, side, unedited, runner)
    second = _one_process(root, declaration, picker, case_name, side, unedited, runner)
    if fault := next((payload for payload in (first, second) if payload[0] == "fault"), None):
        raise ReferenceValueError(f"{declaration.item} {case_name}.{side}: a capture process failed: {fault[1]}")
    failed = [payload for payload in (first, second) if payload[0] == "value"]
    if failed:
        if len(failed) == 2:
            if failed[0][1] != failed[1][1]:
                raise ReferenceValueError(
                    f"{declaration.item} {case_name}.{side}: the two runs failed differently: "
                    f"{failed[0][1]} / {failed[1][1]}"
                )
            if side == "today":
                raise ReferenceValueError(f"{declaration.item} {case_name}.today: the text failed: {failed[0][1]}")
            return ("failed", failed[0][1], None)
        good = first if first[0] == "ok" else second
        raise ReferenceValueError(
            f"{declaration.item} {case_name}.{side}: one run failed ({failed[0][1]}) and one succeeded"
            f" (outputs {sorted(good[1])})"
        )
    first_outputs, first_digests = first[1], first[2]
    second_outputs, second_digests = second[1], second[2]
    if first_digests != second_digests:
        raise ReferenceValueError(f"{declaration.item} {case_name}.{side}: the two runs gave different digests")
    differences = {name: kind for name, kind in compare_old(first_outputs, second_outputs).items() if kind != IDENTICAL}
    if differences:
        detail = ", ".join(f"{name} ({kind})" for name, kind in sorted(differences.items()))
        raise ReferenceValueError(f"{declaration.item} {case_name}.{side}: the two runs differ: {detail}")
    return ("value", first_outputs, first_digests)


def capture(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str | None,
    side: str,
    *,
    runner: Callable[..., lift_runner.OldSide] = lift_runner.run_lift,
) -> Stored:
    """Run one case twice in two processes and store the result only when the two runs agree."""
    _check_side(side)
    _require_environment(side)
    case_name, _ = lift_runner._choose_case(declaration, case)
    kind, payload, digests = _two_runs(root, declaration, picker, case_name, side, runner)
    if kind == "failed":
        current = _current_digests(root, declaration, picker, case_name, "old")
        return _store_unverified(root, declaration.item, case_name, current, payload)
    assert digests is not None
    return _store(root, declaration.item, case_name, side, digests, payload)


def _child(
    writer: Any,
    root: Path,
    declaration: Declaration,
    picker: Any,
    case: str,
    side: str,
    unedited: bool,
    runner: Any,
) -> None:
    name = _environment_name(side)
    try:
        with _calculation_settings(name):
            random.seed()
            np.random.seed()
            try:
                result = runner(root, declaration, picker, case=case, unedited=unedited)
            except Exception as error:
                with contextlib.suppress(Exception):
                    writer.send(("value", _clean_error(error)))
                return
            try:
                writer.send(("ok", dict(result.outputs), result.digests))
            except Exception as error:
                with contextlib.suppress(Exception):
                    writer.send(("fault", f"the run's outputs could not be sent back: {_clean_error(error)}"))
    except Exception as error:
        with contextlib.suppress(Exception):
            writer.send(("fault", f"the {name} settings failed: {_clean_error(error)}"))
    finally:
        writer.close()


def _one_process(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str,
    side: str,
    unedited: bool,
    runner: Callable[..., lift_runner.OldSide],
) -> tuple:
    try:
        context = multiprocessing.get_context("fork")
    except ValueError as error:
        raise ReferenceValueError("capture needs the fork start method to run its two processes") from error
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(target=_child, args=(writer, root, declaration, picker, case, side, unedited, runner))
    process.start()
    writer.close()
    payload: tuple | None
    try:
        payload = reader.recv()
    except EOFError:
        payload = None
    finally:
        reader.close()
        process.join()
    if payload is None:
        return ("fault", f"the process gave no result (exit status {process.exitcode})")
    if process.exitcode != 0:
        return ("fault", f"the process exited with status {process.exitcode}: {payload[1]}")
    return payload


def _current_digests(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str,
    side: str,
) -> Digests:
    """The five digests the current declaration, picker, case, texts and environment give."""
    _, chosen = lift_runner._choose_case(declaration, case)
    _, case_digest = lift_runner._case_spec(chosen)
    keys = (*declaration.supporting, declaration.item)
    lift_runner._adapted_declared(root, keys, declaration)
    _, texts_digest = lift_runner._read_texts(root, keys, declaration.adapted and side == "today")
    return Digests(
        texts=texts_digest,
        prepare=lift_runner.declaration_digest(declaration.prepare),
        picker=lift_runner.declaration_digest(picker),
        case=case_digest,
        environment=lift_runner.environment_digest(),
    )


def _identity(side: str) -> Identity:
    return environment.identity("old" if side == "old" else "test")


def _file_identity(side: str) -> Identity:
    """The identity the current lock and settings files give the named side."""
    lock = environment.read_lock(environment.lock_path(_environment_name(side)))
    settings = environment.read_settings()
    return Identity(
        lock_digest=lock.digest,
        python_version=lock.python,
        machine=lock.machine,
        settings_digest=settings.digest,
    )


def _expected_identity(side: str) -> Identity:
    """The current facts the stored records of one side must match."""
    if side == "old":
        return _file_identity("old")
    return environment.identity("test")


def environment_differences(root: Path) -> list[environment.Mismatch]:
    """One Mismatch for each side and identity fact the stored records disagree with on the current files.

    A record that cannot be read is left to the check that reports damage.
    """
    by_side: dict[str, list[Stored]] = {}
    for item, case, side in _stored_records(root):
        try:
            record = load(root, item, case, side)
        except ReferenceValueError:
            continue
        by_side.setdefault(side, []).append(record)
    found: list[environment.Mismatch] = []
    for side in SIDES:
        records = by_side.get(side, [])
        if not records:
            continue
        expected = _expected_identity(side)
        for field in IDENTITY_FIELDS:
            differing = [record for record in records if getattr(record.identity, field) != getattr(expected, field)]
            if not differing:
                continue
            label = _IDENTITY_LABELS[field]
            values = sorted({getattr(record.identity, field) for record in differing})
            found.append(
                environment.Mismatch(
                    f"{label} on the {side} side ({len(differing)} records)",
                    getattr(expected, field),
                    ", ".join(values),
                )
            )
    return found


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _store(
    root: Path,
    item_key: str,
    case: str,
    side: str,
    digests: Digests,
    outputs: Mapping[str, Any],
) -> Stored:
    item = _item(item_key)
    data = value_codec.encode(outputs)
    npz_file = archive_path(root, item, case, side)
    _atomic_write(npz_file, data)
    _atomic_write(
        record_path(root, item, case, side),
        _record_bytes(item_key, digests, value_codec.label(data), None, _identity(side)),
    )
    return load(root, item, case, side)


def _store_unverified(root: Path, item_key: str, case: str, digests: Digests, error: str) -> Stored:
    item = _item(item_key)
    npz_file = archive_path(root, item, case, "old")
    npz_file.unlink(missing_ok=True)
    _atomic_write(
        record_path(root, item, case, "old"),
        _record_bytes(item_key, digests, None, error, _identity("old")),
    )
    return load(root, item, case, "old")


def _digests(json_file: Path, value: Any) -> Digests:
    if not isinstance(value, dict) or set(value) != set(DIGEST_FIELDS):
        raise ReferenceValueError(f"{json_file}: digests must hold exactly {', '.join(DIGEST_FIELDS)}")
    if not all(isinstance(value[name], str) and value[name] for name in DIGEST_FIELDS):
        raise ReferenceValueError(f"{json_file}: every digest must be a non-empty string")
    return Digests(**{name: value[name] for name in DIGEST_FIELDS})


def _record_identity(json_file: Path, value: Any) -> Identity:
    if not isinstance(value, dict) or set(value) != set(IDENTITY_FIELDS):
        raise ReferenceValueError(f"{json_file}: identity must hold exactly {', '.join(IDENTITY_FIELDS)}")
    if not all(isinstance(value[name], str) and value[name] for name in IDENTITY_FIELDS):
        raise ReferenceValueError(f"{json_file}: every identity fact must be a non-empty string")
    return Identity(**{name: value[name] for name in IDENTITY_FIELDS})


def _load_record(root: Path, item: Item, case: str, side: str) -> Stored:
    json_file = record_path(root, item, case, side)
    npz_file = archive_path(root, item, case, side)
    try:
        raw = json_file.read_bytes()
    except OSError as error:
        raise ReferenceValueError(f"{json_file}: cannot be read: {error}") from error
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ReferenceValueError(f"{json_file}: not readable JSON: {error}") from error
    if not isinstance(data, dict):
        raise ReferenceValueError(f"{json_file}: the record must be a JSON object")
    if unknown := sorted(set(data) - set(_RECORD_FIELDS)):
        raise ReferenceValueError(f"{json_file}: unknown fields: {', '.join(unknown)}")
    if missing := [name for name in _RECORD_FIELDS if name not in data]:
        raise ReferenceValueError(f"{json_file}: lacks fields: {', '.join(missing)}")
    digests = _digests(json_file, data["digests"])
    identity = _record_identity(json_file, data["identity"])
    source = data["source"]
    if not isinstance(source, str) or source != item.key:
        raise ReferenceValueError(f"{json_file}: the record names source {source!r}, not {item.key!r}")
    archive, error = data["archive"], data["error"]
    if archive is not None and (not isinstance(archive, str) or not archive):
        raise ReferenceValueError(f"{json_file}: archive must be a labelled digest or null")
    if error is not None and (not isinstance(error, str) or not error.strip()):
        raise ReferenceValueError(f"{json_file}: error must be text or null")
    if (archive is None) == (error is None):
        raise ReferenceValueError(f"{json_file}: a record holds an archive or an error, not both and not neither")
    outputs: Mapping[str, Any] | None = None
    if error is not None:
        if npz_file.exists():
            raise ReferenceValueError(f"{json_file}: an unverified record has an archive beside it")
    else:
        try:
            stored = npz_file.read_bytes()
        except OSError as exc:
            raise ReferenceValueError(f"{json_file}: the archive {npz_file.name} cannot be read: {exc}") from exc
        if value_codec.label(stored) != archive:
            raise ReferenceValueError(f"{json_file}: the archive digest does not match the archive")
        try:
            outputs = value_codec.decode(stored)
        except value_codec.CodecError as exc:
            raise ReferenceValueError(f"{json_file}: the archive does not decode: {exc}") from exc
    return Stored(
        item=item.key,
        case=case,
        side=side,
        digests=digests,
        identity=identity,
        source=source,
        archive=archive,
        error=error,
        outputs=outputs,
        path=json_file,
    )


def load(root: Path, item: str | Item, case: str, side: str) -> Stored:
    """Read one record and its outputs, naming any damage or mismatch as ``ReferenceValueError``."""
    parsed = _item(item)
    _check_side(side)
    _check_case(case)
    return _load_record(root, parsed, case, side)


def _same_values(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if set(left) != set(right):
        return False
    comparison = compare.compare({}, left, right)
    return all(outcome.agrees for outcome in comparison.outputs.values())


def compare_old(old: Mapping[str, Any], today: Mapping[str, Any]) -> dict[str, str]:
    """Classify every output of old against today.

    Each value is ``IDENTICAL``, ``NUMBERS`` (different in numbers only, with the same missing
    places, structure, coordinates, dtypes and text) or ``DIFFERENT`` (a difference in missing
    values, coordinates, dtype, text or shape, or an output present on one side only).
    """
    exact = compare.compare({}, old, today)
    loose = compare.compare({name: _AnyNumbers() for name in set(old) & set(today)}, old, today)
    classified: dict[str, str] = {}
    for name in sorted(set(old) | set(today), key=str):
        outcome = exact.outputs.get(name)
        if outcome is None:
            classified[name] = DIFFERENT
        elif outcome.agrees:
            classified[name] = IDENTICAL
        elif loose.outputs[name].agrees:
            classified[name] = NUMBERS
        else:
            classified[name] = DIFFERENT
    return classified


def _problems(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str,
    side: str,
    record: Stored,
) -> tuple[str, ...]:
    problems: list[str] = []
    try:
        expected_digests = _current_digests(root, declaration, picker, case, side)
    except Exception as error:
        problems.append(f"outdated: the current text and declaration cannot be read: {type(error).__name__}: {error}")
    else:
        fields = ("texts", "prepare", "picker", "case")
        changed = [name for name in fields if getattr(record.digests, name) != getattr(expected_digests, name)]
        if changed:
            problems.append(f"outdated: {', '.join(changed)} digest changed")
    try:
        expected_identity = _expected_identity(side)
    except (OSError, ValueError) as error:
        problems.append(f"outdated: the environment files cannot be read: {error}")
    else:
        changed = [
            label
            for field, label in _IDENTITY_LABELS.items()
            if getattr(record.identity, field) != getattr(expected_identity, field)
        ]
        if changed:
            problems.append(f"outdated: {', '.join(changed)} changed")
    return tuple(problems)


def status(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str,
    side: str,
) -> Status:
    """Check one stored record against the current declaration, texts, picker and environment."""
    _check_side(side)
    _check_case(case)
    item = _item(declaration.item)
    key = f"{item.key} {case}.{side}"
    json_file = record_path(root, item, case, side)
    if not json_file.is_file():
        return Status(key, None, ("missing",))
    try:
        record = _load_record(root, item, case, side)
    except ReferenceValueError as error:
        return Status(key, None, (f"damaged: {error}",))
    return Status(key, record, _problems(root, declaration, picker, case, side, record))


def check(root: Path, expected: Iterable[Expected]) -> Result:
    """Name every missing, outdated or damaged record among the expected ones."""
    targets = list(expected)
    findings: list[str] = []
    for target in targets:
        state = status(root, target.declaration, target.picker, target.case, target.side)
        for problem in state.problems:
            findings.append(f"{state.key}: {problem}")
    if findings:
        return Findings(tuple(findings))
    return Clean({"records": len(targets)})


def oracle_unstable(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str,
    outputs: Mapping[str, Any],
) -> bool:
    """True when a valid today record exists and the live outputs differ from it.

    Only a valid today record is used: a missing, outdated or damaged record, and an old record,
    are never read here, and the live comparison goes on without them.
    """
    state = status(root, declaration, picker, case, "today")
    record = state.record
    if not state.usable or record is None:
        return False
    return not record.agrees(outputs)


@dataclass(frozen=True)
class Renewal:
    """What one lock renewal did, or refused to do."""

    lock: Path
    digest: str
    applied: bool
    differences: tuple[str, ...]
    open: tuple[str, ...]
    today: tuple[str, ...]
    licences: tuple[str, ...]


def _stored(root: Path, item: str, case: str, side: str) -> tuple[Stored | None, str | None]:
    """One record, or the problem that it is missing or damaged."""
    json_file = record_path(root, item, case, side)
    if not json_file.is_file():
        return None, "missing"
    try:
        return load(root, item, case, side), None
    except ReferenceValueError as error:
        return None, f"damaged: {error}"


def _stored_records(root: Path) -> list[tuple[str, str, str]]:
    """``(item key, case, side)`` of every stored record under the reference values folder."""
    folder = root / RECORDS_DIR
    if not folder.is_dir():
        return []
    found: list[tuple[str, str, str]] = []
    for path in sorted(folder.rglob("*.json")):
        relative = path.relative_to(folder).parts
        if len(relative) < 3:
            continue
        side = (
            "old" if relative[-1].endswith(".old.json") else "today" if relative[-1].endswith(".today.json") else None
        )
        if side is None:
            continue
        case = relative[-1][: -len(f".{side}.json")]
        legacy_path = "/".join(relative[:-2])
        try:
            item = parse_key(f"{legacy_path}:{relative[-2]}")
        except ValueError:
            continue
        found.append((item.key, case, side))
    return found


def _ruled(
    entries: tuple[Any, ...],
    kind: str,
    item: str,
    output: str,
    cases: str | Iterable[str],
) -> bool:
    wanted = {cases} if isinstance(cases, str) else set(cases)
    return any(
        entry.kind == kind and entry.item == item and entry.output == output and wanted <= set(entry.cases)
        for entry in entries
    )


def renew(
    root: Path,
    lock: Path,
    expected: Iterable[Expected],
    *,
    moved: Callable[..., Mapping[str, Any]] | None = None,
) -> Renewal:
    """Renew the lock together with every stored value and every tolerance.

    Runs under the new lock: every declared item's today run is compared with its old record and
    with its last today record, and every licence record under ``tests/equivalence/licences/`` is
    measured again with ``licence.measure``. A grown tolerance needs a ``tolerance`` ruling and a
    change in missing values, coordinates, dtype or text needs a ``renewal`` ruling; a tolerance
    that cannot be measured also stops the renewal. While anything is open nothing is replaced.
    When nothing is open the lock, the today records and the licence records are replaced together.

    A stored record under ``reference_values/`` that no target runs opens a line, so the lock is
    never replaced while a stored value would keep naming the old lock.
    """
    from hydro_fetch.equivalence import licence as licence_module

    lock_file = Path(lock)
    new_lock = environment.read_lock(lock_file)
    targets = list(expected)
    mismatches = environment.compare(None, lock=new_lock)
    if mismatches:
        detail = "; ".join(str(mismatch) for mismatch in mismatches)
        raise ReferenceValueError(f"renew must run under the new lock: {detail}")
    settings = environment.read_settings()
    identity = Identity(
        lock_digest=new_lock.digest,
        python_version=platform.python_version(),
        machine=platform.machine(),
        settings_digest=settings.digest,
    )
    rules = rulings.read(root).entries if rulings.path(root).is_file() else ()
    differences: list[str] = []
    opened: list[str] = []
    staged: dict[Path, bytes] = {}
    renewed_today: list[str] = []
    seen: set[tuple[str, str]] = set()
    for target in targets:
        declaration, picker, case = target.declaration, target.picker, target.case
        item = parse_key(declaration.item).key
        if (item, case) in seen:
            continue
        seen.add((item, case))
        where = f"{item} {case}"
        runner = target.runner or lift_runner.run_lift
        try:
            with _calculation_settings(_environment_name("today")):
                result = runner(root, declaration, picker, case=case)
        except (ValueError, lift_runner.LiftError, OSError) as error:
            opened.append(f"{where}: cannot be run: {error}")
            continue
        outputs = dict(result.outputs)
        old_record, old_problem = _stored(root, item, case, "old")
        today_record, today_problem = _stored(root, item, case, "today")
        if old_problem is not None:
            opened.append(f"{where}: the old record is {old_problem}")
        if today_problem is not None:
            opened.append(f"{where}: the today record is {today_problem}")
        for label, stored in (("old", old_record), ("today", today_record)):
            if stored is None or stored.outputs is None:
                continue
            classified = compare_old(stored.outputs, outputs)
            for name in sorted(classified, key=str):
                kind = classified[name]
                if kind == DIFFERENT:
                    if not _ruled(rules, "renewal", item, name, case):
                        opened.append(
                            f"{where} {name}: differs in missing values, coordinates, dtype or text from the "
                            f"{label} record without a renewal ruling"
                        )
                    differences.append(f"{where} {name}: a structural difference from the {label} record")
                elif kind == NUMBERS:
                    amount = compare.compare({}, stored.outputs, outputs).outputs[name].largest_difference
                    differences.append(f"{where} {name}: numbers changed from the {label} record by {amount!r}")
        data = value_codec.encode(outputs)
        payload = {
            "archive": value_codec.label(data),
            "digests": asdict(result.digests),
            "error": None,
            "identity": identity.as_dict(),
            "source": item,
        }
        staged[archive_path(root, item, case, "today")] = data
        staged[record_path(root, item, case, "today")] = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        )
        renewed_today.append(where)
    for stored_item, stored_case, stored_side in _stored_records(root):
        if (stored_item, stored_case) not in seen:
            opened.append(f"{stored_item} {stored_case}.{stored_side}: the stored value is not run by any target")
    declared_by_item: dict[str, tuple[Declaration, Callable[..., Mapping[str, Any]]]] = {}
    for target in targets:
        declared_by_item.setdefault(parse_key(target.declaration.item).key, (target.declaration, target.picker))
    systems = licence_module.read_all(root)
    staged_records: dict[str, tuple[Any, ...]] = {}
    for system, records in systems.items():
        updated: list[Any] = []
        for record in records:
            where = f"{record.item} output {record.output!r}"
            if empty := record.empty_fields():
                opened.append(f"{where}: the record has empty field(s): {', '.join(empty)}")
                updated.append(record)
                continue
            declared = declared_by_item.get(record.item)
            if declared is None:
                opened.append(f"{where}: cannot be measured; no declared test runs this item")
                updated.append(record)
                continue
            declaration, picker = declared
            problem = licence_module.record_problem(root, declaration, picker, record, check_lock=False)
            if problem is not None:
                opened.append(f"{where}: cannot be measured: {problem}")
                updated.append(record)
                continue
            case_names = [entry.case for entry in record.cases]
            pin = new_lock.pins.get(environment.canonical_name(record.library))
            to_version = record.to_version
            if pin is not None and to_version == pin:
                to_version = record.from_version
            if pin is not None and to_version == pin:
                opened.append(
                    f"{where}: cannot be measured: the new lock pins {record.library} at {pin}, both recorded versions"
                )
                updated.append(record)
                continue
            try:
                measured = licence_module.measure(
                    root,
                    declaration,
                    picker,
                    library=record.library,
                    to_version=to_version,
                    step=record.step,
                    reason=record.reason,
                    confirmed_by=record.confirmed_by,
                    confirmed_at=record.confirmed_at,
                    outputs=[record.output],
                    cases=case_names,
                    lock=lock_file,
                    moved=moved,
                )
            except (ValueError, lift_runner.LiftError) as error:
                opened.append(f"{where}: cannot be measured: {error}")
                updated.append(record)
                continue
            result = next((found for found in measured if found.output == record.output), None)
            if result is None or result.structural is not None:
                cause = "the output is absent" if result is None else result.structural
                opened.append(f"{where}: cannot be measured: {cause}")
                updated.append(record)
                continue
            difference = result.difference or 0.0
            difference_64 = result.difference_64bit or 0.0
            if record.measured_difference is not None and difference > record.measured_difference:
                if not _ruled(rules, "tolerance", record.item, record.output, case_names):
                    opened.append(
                        f"{where}: the measured difference grew from {record.measured_difference!r} to "
                        f"{difference!r} without a tolerance ruling"
                    )
                    updated.append(record)
                    continue
                differences.append(
                    f"{where}: the measured difference grew from {record.measured_difference!r} to "
                    f"{difference!r}, by ruling"
                )
            elif record.measured_difference is not None and difference < record.measured_difference:
                differences.append(
                    f"{where}: the measured difference fell from {record.measured_difference!r} to {difference!r}"
                )
            digests = {name: lift_runner._case_spec(declaration.cases[name])[1] for name in case_names}
            updated.append(
                replace(
                    record,
                    from_version=pin or record.from_version,
                    to_version=to_version,
                    lock_digest=new_lock.digest,
                    cases=tuple(licence_module.CaseDigest(name, digests[name]) for name in case_names),
                    measured_difference=difference,
                    difference_64bit=difference_64,
                )
            )
        staged_records[system] = tuple(updated)
    if not opened:
        staged[environment.lock_path("test")] = lock_file.read_bytes()
        for system, records in staged_records.items():
            path = licence_module.licence_path(root, system)
            staged[path] = licence_module.format_system(system, records).encode("utf-8")
        for path, data in staged.items():
            _atomic_write(path, data)
    applied = not opened
    return Renewal(
        lock=lock_file,
        digest=new_lock.digest,
        applied=applied,
        differences=tuple(differences),
        open=tuple(opened),
        today=tuple(renewed_today) if applied else (),
        licences=tuple(sorted(staged_records)) if applied else (),
    )


def load_module_file(path: Path, *, prefix: str = "_module") -> Any:
    """Execute one Python file as a module registered in ``sys.modules`` under a unique name.

    The registration lets ``inspect.getmodule`` find a function defined there, which the
    declaration and operation-class digests need. The entry is removed when the file cannot run.
    """
    name = f"{prefix}_{abs(hash(str(path)))}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ReferenceValueError(f"{path}: cannot be imported")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _discover_targets(root: Path, modules: Sequence[Path]) -> list[Expected]:
    """Every ``Expected`` a corpus module declares at its top level."""
    files = list(modules)
    if not files:
        folder = root / RECORDS / "corpus"
        files = [
            path
            for path in sorted(folder.glob("*/*.py")) + sorted(folder.glob("*.py"))
            if path.name not in {"__init__.py", "conftest.py"}
        ]
    found: list[Expected] = []
    seen: set[tuple[str, str, str]] = set()
    for path in files:
        module = load_module_file(path, prefix="_renew_corpus")
        for value in vars(module).values():
            items = value if isinstance(value, list | tuple | set) else [value]
            for item in items:
                if not isinstance(item, Expected):
                    continue
                key = (item.declaration.item, item.case, item.side)
                if key not in seen:
                    seen.add(key)
                    found.append(item)
    return found


@dataclass(frozen=True)
class Recapture:
    """What one recapture compared, and what stopped it from writing."""

    side: str
    against: str
    values: int
    failed: int
    left_out: int
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """True when every difference is explained and the records may be written."""
        return not self.problems


@dataclass(frozen=True)
class _ReadingRow:
    """The changes one reading list names for one item."""

    item: str
    added: frozenset[tuple[str, str]]
    removed: frozenset[tuple[str, str]]
    moved: frozenset[tuple[str, str]]
    errors: Mapping[str, str]


def _case_output(name: str) -> tuple[str, str]:
    case, slash, output = name.partition("/")
    if not case:
        raise ReferenceValueError(f"changes name {name!r} must name a case and an output as case/output")
    if not slash:
        return case, "*"
    if not output:
        raise ReferenceValueError(f"changes name {name!r} must name a case and an output as case/output")
    return case, output


def _read_changes(paths: Sequence[Path]) -> tuple[dict[str, _ReadingRow], list[str]]:
    """Read the ``[[row]]`` entries of the named TOML files and name an item met twice."""
    rows: dict[str, _ReadingRow] = {}
    owner: dict[str, Path] = {}
    problems: list[str] = []
    for path in paths:
        try:
            data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise ReferenceValueError(f"{path}: cannot be read as a changes file: {error}") from error
        entries = data.get("row", [])
        if not isinstance(entries, list):
            raise ReferenceValueError(f"{path}: a changes file must hold [[row]] entries")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("item"), str) or not entry["item"]:
                raise ReferenceValueError(f"{path}: every [[row]] must name an item")
            item = str(entry["item"])
            if item in owner:
                where = str(path) if owner[item] == Path(path) else f"{owner[item]} and {path}"
                problems.append(f"{item}: named by more than one row ({where})")
                continue
            owner[item] = Path(path)
            lists: dict[str, frozenset[tuple[str, str]]] = {}
            for name in ("added", "removed", "moved"):
                values = entry.get(name, [])
                if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
                    raise ReferenceValueError(f"{path}: {item} {name} must be a list of case/output names")
                lists[name] = frozenset(_case_output(value) for value in values)
            errors = entry.get("errors", {})
            if not isinstance(errors, dict) or not all(isinstance(value, str) and value for value in errors.values()):
                raise ReferenceValueError(f"{path}: {item} errors must give the new error text of each case")
            rows[item] = _ReadingRow(item, lists["added"], lists["removed"], lists["moved"], errors)
    return rows, problems


def _archive_records(root: Path, ref: str, folder: Path) -> None:
    """Extract the stored reference values of commit ``ref`` into ``folder``."""
    verify = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        raise ReferenceValueError(f"{ref!r} is not a commit of {root}")
    present = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{ref}:{RECORDS_DIR}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if present.returncode != 0:
        return
    archived = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", ref, "--", RECORDS_DIR],
        capture_output=True,
        check=False,
    )
    if archived.returncode != 0:
        raise ReferenceValueError(
            f"git archive {ref} failed: {archived.stderr.decode('utf-8', errors='replace').strip()}"
        )
    with tarfile.open(fileobj=io.BytesIO(archived.stdout), mode="r:") as archive:
        archive.extractall(folder, filter="data")


def _records_at(root: Path, side: str) -> dict[str, dict[str, Stored]]:
    """The stored records of one side in the extracted comparison tree, by item and case."""
    found: dict[str, dict[str, Stored]] = {}
    for item, case, recorded_side in _stored_records(root):
        if recorded_side != side:
            continue
        try:
            record = load(root, item, case, side)
        except ReferenceValueError as error:
            raise ReferenceValueError(
                f"{item} {case}.{side} at the comparison commit cannot be read: {error}"
            ) from error
        found.setdefault(item, {})[case] = record
    return found


def _listed(entries: Iterable[tuple[str, str]], pair: tuple[str, str]) -> bool:
    return pair in entries or (pair[0], "*") in entries


def _identical_value(left: Any, right: Any) -> bool:
    return compare_old({"value": left}, {"value": right}).get("value") == IDENTICAL


def _record_bytes(
    item: str,
    digests: Digests,
    archive: str | None,
    error: str | None,
    identity: Identity,
) -> bytes:
    payload = {
        "archive": archive,
        "digests": asdict(digests),
        "error": error,
        "identity": identity.as_dict(),
        "source": _item(item).key,
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _item_problems(
    item: str,
    against: str,
    ref_cases: Mapping[str, Stored],
    current: Mapping[str, tuple[str, Any]],
    row: _ReadingRow | None,
) -> list[str]:
    """Name every unexplained difference between the records at ``against`` and the runs now."""
    added = row.added if row is not None else frozenset()
    removed = row.removed if row is not None else frozenset()
    moved = row.moved if row is not None else frozenset()
    errors = row.errors if row is not None else {}
    problems: list[str] = []
    ref_outputs: dict[tuple[str, str], Any] = {}
    cur_outputs: dict[tuple[str, str], Any] = {}
    for case, record in ref_cases.items():
        if record.outputs is not None:
            for name, value in record.outputs.items():
                ref_outputs[(case, str(name))] = value
    for case, (kind, outputs) in current.items():
        if kind == "value":
            for name, value in outputs.items():
                cur_outputs[(case, str(name))] = value
    for case in sorted(set(ref_cases) | set(current), key=str):
        record = ref_cases.get(case)
        found = current.get(case)
        if record is None:
            assert found is not None
            kind, payload = found
            if kind == "failed" and not _listed(added, (case, "*")):
                problems.append(f"{item} {case}: a new failed case is not named in a changes file")
            elif kind == "value" and not payload and not _listed(added, (case, "*")):
                problems.append(f"{item} {case}: a new case with no output is not named in a changes file")
            continue
        if found is None:
            if record.outputs is None:
                if not _listed(removed, (case, "*")):
                    problems.append(f"{item} {case}: a failed text that is gone is not named in a changes file")
            elif not record.outputs and not _listed(removed, (case, "*")):
                problems.append(f"{item} {case}: a case with no output that is gone is not named in a changes file")
            continue
        kind, payload = found
        if kind == "error":
            continue
        if record.outputs is None:
            if kind == "failed":
                if payload != record.error and payload != errors.get(case):
                    problems.append(
                        f"{item} {case}: the text failed with a different error ({payload!r}, before {record.error!r})"
                    )
            elif not payload or any((case, str(name)) not in added for name in payload):
                problems.append(f"{item} {case}: the text failed at {against} and runs now")
        elif kind == "failed":
            problems.append(f"{item} {case}: the text ran at {against} and now fails: {payload}")
        else:
            for name in sorted(set(record.outputs) & set(payload), key=str):
                if not _identical_value(record.outputs[name], payload[name]):
                    problems.append(f"{item} {case}/{name}: differs from {against}")
    gone = set(ref_outputs) - set(cur_outputs)
    new = set(cur_outputs) - set(ref_outputs)
    explained_new = {pair for pair in new if _listed(added, pair)}
    explained_gone = {pair for pair in gone if _listed(removed, pair)}
    consumed_gone: set[tuple[str, str]] = set()
    consumed_new: set[tuple[str, str]] = set()
    # A moved old place is handled before a moved new place, so a move whose old
    # and new names are both listed pairs those two places and nothing else.
    listed_old = {place for place in moved if place in ref_outputs and place not in cur_outputs}
    order = sorted(moved, key=lambda pair: (0 if pair in listed_old else 1, pair))
    for pair in order:
        case, output = pair
        if pair in cur_outputs and output != "*":
            if pair in consumed_new:
                continue
            old_places = [place for place in sorted(gone) if place[1] == output and place not in consumed_gone]
            if not old_places:
                old_places = [
                    other
                    for other in sorted(moved)
                    if other in ref_outputs and other not in cur_outputs and other not in consumed_gone
                ]
            if not old_places:
                problems.append(f"{item} {case}/{output}: a moved output has no old place at {against}")
                continue
            matches = [place for place in old_places if _identical_value(cur_outputs[pair], ref_outputs[place])]
            if not matches:
                problems.append(f"{item} {case}/{output}: a moved output differs from its old place")
                continue
            explained_new.add(pair)
            explained_gone.add(matches[0])
            consumed_new.add(pair)
            consumed_gone.add(matches[0])
        elif pair in ref_outputs and pair not in cur_outputs:
            if pair in consumed_gone:
                continue
            named_new = [
                other
                for other in sorted(moved)
                if other in cur_outputs and other not in ref_outputs and other not in consumed_new
            ]
            new_places = named_new + [
                place
                for place in sorted(new)
                if place[1] == output and place not in consumed_new and place not in named_new
            ]
            if not new_places:
                continue
            matches = [place for place in new_places if _identical_value(cur_outputs[place], ref_outputs[pair])]
            if not matches:
                problems.append(f"{item} {case}/{output}: a moved output differs from its new place")
                continue
            explained_gone.add(pair)
            explained_new.add(matches[0])
            consumed_gone.add(pair)
            consumed_new.add(matches[0])
    for pair in sorted(new - explained_new):
        problems.append(f"{item} {pair[0]}/{pair[1]}: a new output is not named in a changes file")
    for pair in sorted(gone - explained_gone):
        problems.append(f"{item} {pair[0]}/{pair[1]}: a gone output is not named in a changes file")
    return problems


def recapture(
    root: Path,
    side: str,
    *,
    against: str = "HEAD",
    changes: Sequence[str | Path] = (),
    listed: bool = False,
    write: bool = False,
    modules: Sequence[Path] = (),
) -> Recapture:
    """Make the stored values of one side again and compare them with the records of a commit.

    Every declared case is run twice, as ``capture`` does. A difference is explained by the
    ``--changes`` files; anything else is a problem and nothing is written. With ``write`` and no
    problem the records are replaced together at the end and a case that is gone is removed.

    A text that failed at ``against`` and runs now is explained only when ``added`` names every one
    of its outputs as ``case/output``; one that fails with another error only when ``errors`` gives
    that error text for the case, word for word.
    """
    _check_side(side)
    root = Path(root)
    _require_environment(side)
    rows, problems = _read_changes([Path(path) for path in changes])
    problems = list(problems)
    targets = [target for target in _discover_targets(root, list(modules)) if target.side == side]
    by_item: dict[str, list[Expected]] = {}
    for target in targets:
        by_item.setdefault(target.declaration.item, []).append(target)
    if listed:
        chosen = {item: entries for item, entries in by_item.items() if item in rows}
        left_out = len(by_item) - len(chosen)
    else:
        chosen = dict(by_item)
        left_out = 0
    values = 0
    failed = 0
    staged: dict[Path, bytes] = {}
    dropped: set[Path] = set()
    with tempfile.TemporaryDirectory(prefix="hydro_fetch_recapture_") as folder:
        ref_root = Path(folder)
        _archive_records(root, against, ref_root)
        at_ref = _records_at(ref_root, side)
        named_at_ref = set(at_ref) & set(rows)
        items = sorted(set(chosen) | (named_at_ref if listed else set(at_ref)))
        for item in sorted(set(rows) - set(by_item) - set(at_ref)):
            problems.append(
                f"{item}: named by a changes file, but no module declares it and no record at {against} holds it"
            )
        for item in items:
            current: dict[str, tuple[str, Any]] = {}
            for target in chosen.get(item, []):
                case = target.case
                try:
                    kind, payload, digests = _two_runs(
                        root,
                        target.declaration,
                        target.picker,
                        case,
                        side,
                        target.runner or lift_runner.run_lift,
                    )
                except ReferenceValueError as error:
                    problems.append(str(error))
                    current[case] = ("error", str(error))
                    continue
                if kind == "failed":
                    failed += 1
                    current[case] = ("failed", payload)
                    if write:
                        record_digests = _current_digests(root, target.declaration, target.picker, case, "old")
                        staged[record_path(root, item, case, side)] = _record_bytes(
                            item, record_digests, None, payload, _identity(side)
                        )
                        dropped.add(archive_path(root, item, case, side))
                else:
                    values += 1
                    assert digests is not None
                    current[case] = ("value", payload)
                    if write:
                        data = value_codec.encode(payload)
                        staged[archive_path(root, item, case, side)] = data
                        staged[record_path(root, item, case, side)] = _record_bytes(
                            item, digests, value_codec.label(data), None, _identity(side)
                        )
            ref_cases = at_ref.get(item, {})
            problems.extend(_item_problems(item, against, ref_cases, current, rows.get(item)))
            if write:
                for case in ref_cases:
                    if case in current:
                        continue
                    dropped.add(record_path(root, item, case, side))
                    dropped.add(archive_path(root, item, case, side))
        if not problems and write:
            for path, data in staged.items():
                _atomic_write(path, data)
            for path in dropped:
                path.unlink(missing_ok=True)
    return Recapture(side, against, values, failed, left_out, tuple(problems))


def _build_renewal_environment(lock: environment.Lock, folder: Path) -> Path:
    """Build a temporary test environment from the new lock file and return its Python."""
    uv = shutil.which("uv")
    if uv is None:
        raise ReferenceValueError("uv is needed to build the renewal environment, and it is not on PATH")
    python = folder / "bin" / "python"
    commands = [
        [uv, "venv", "--python", lock.python, "--clear", str(folder)],
        [uv, "pip", "sync", "--require-hashes", "--python", str(python), str(lock.path)],
    ]
    for command in commands:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ReferenceValueError(
                f"{' '.join(command)} failed with exit {completed.returncode}: {completed.stderr.strip()}"
            )
    return python


def _renew_in_new_environment(root: Path, lock_file: Path, modules: Sequence[Path]) -> int:
    """Run the renewal command in a temporary environment built from the new lock."""
    lock = environment.read_lock(lock_file)
    settings = environment.read_settings()
    with tempfile.TemporaryDirectory(prefix="hydro_fetch_renew_") as folder:
        python = _build_renewal_environment(lock, Path(folder) / "env")
        environ = {
            **os.environ,
            **dict(settings.process),
            "PATH": os.pathsep.join([str(python.parent), os.environ.get("PATH", "")]),
            "PYTHONPATH": str(environment.ROOT / "src"),
            "VIRTUAL_ENV": str(python.parent.parent),
            environment.ENVIRONMENT_VARIABLE: "test",
            _RENEW_CHILD_VARIABLE: "1",
        }
        command = [
            str(python),
            "-m",
            "hydro_fetch.equivalence.reference_values",
            "renew",
            "--lock",
            str(lock_file),
            "--root",
            str(root),
        ]
        for module in modules:
            command += ["--module", str(module)]
        return subprocess.run(command, env=environ, check=False).returncode


def _recapture_main(parsed: argparse.Namespace) -> int:
    root = Path(parsed.root).resolve()
    try:
        outcome = recapture(
            root,
            parsed.side,
            against=parsed.against,
            changes=[Path(path).resolve() for path in parsed.changes],
            listed=parsed.listed,
            write=parsed.write,
            modules=[Path(path).resolve() for path in parsed.module],
        )
    except (ReferenceValueError, ValueError, OSError, ImportError, AttributeError, lift_runner.LiftError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if parsed.listed:
        print(f"left out {outcome.left_out} items")
    for line in outcome.problems:
        print(line)
    print(f"compared {outcome.values} values and {outcome.failed} failed texts")
    if outcome.problems:
        print(f"{len(outcome.problems)} problem(s); nothing written")
        return 1
    return 0


def _renew_main(parsed: argparse.Namespace) -> int:
    root = Path(parsed.root).resolve()
    try:
        lock_file = Path(parsed.lock).resolve()
        modules = [Path(path).resolve() for path in parsed.module]
        new_lock = environment.read_lock(lock_file)
        mismatches = environment.compare(None, lock=new_lock)
        if mismatches:
            if os.environ.get(_RENEW_CHILD_VARIABLE):
                for mismatch in mismatches:
                    print(f"error: the renewal environment still differs: {mismatch}", file=sys.stderr)
                return 1
            return _renew_in_new_environment(root, lock_file, modules)
        targets = _discover_targets(root, modules)
        outcome = renew(root, lock_file, targets)
    except (ReferenceValueError, ValueError, OSError, ImportError, AttributeError, lift_runner.LiftError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for line in outcome.differences:
        print(line)
    for line in outcome.open:
        print(f"open: {line}")
    if outcome.applied:
        print(f"renewed the lock, {len(outcome.today)} today records and {len(outcome.licences)} licence files")
        return 0
    print(f"nothing replaced; {len(outcome.open)} item(s) are open")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.equivalence.reference_values",
        description="Stored reference values: make them again, compare them, and renew the lock.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    renew_parser = commands.add_parser("renew", help="renew the lock, the stored values and the tolerances")
    renew_parser.add_argument("--lock", required=True, help="the new lock file")
    renew_parser.add_argument("--root", default=".", help="the repository root")
    renew_parser.add_argument(
        "--module",
        action="append",
        default=[],
        help=(
            "a corpus module that declares Expected targets, narrowing the targets to its items; "
            "by default every corpus module is imported. Every stored value must still be run"
        ),
    )
    recapture_parser = commands.add_parser("recapture", help="make stored values again and compare them with REF")
    recapture_parser.add_argument("--side", required=True, choices=SIDES, help="the side to run")
    recapture_parser.add_argument(
        "--against", default="HEAD", metavar="REF", help="the commit whose records to compare"
    )
    recapture_parser.add_argument(
        "--changes",
        action="extend",
        nargs="+",
        default=[],
        metavar="FILE",
        help="TOML lists of [[row]] entries that explain changed outputs and cases; repeatable",
    )
    recapture_parser.add_argument(
        "--listed", action="store_true", help="run only the items the changes files name and say how many were left out"
    )
    recapture_parser.add_argument(
        "--write", action="store_true", help="replace the records together at the end when nothing is unexplained"
    )
    recapture_parser.add_argument("--root", default=".", help="the repository root")
    recapture_parser.add_argument(
        "--module",
        action="append",
        default=[],
        help="a corpus module that declares Expected targets, narrowing the targets to its items",
    )
    parsed = parser.parse_args(argv)
    if parsed.command == "recapture":
        return _recapture_main(parsed)
    return _renew_main(parsed)


if __name__ == "__main__":
    from hydro_fetch.equivalence.reference_values import main as _main

    sys.exit(_main())
