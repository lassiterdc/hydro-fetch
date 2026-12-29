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
import json
import multiprocessing
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tempfile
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
            digests = _current_digests(root, declaration, picker, case_name, "old")
            return _store_unverified(root, declaration.item, case_name, digests, failed[0][1])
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
    return _store(root, declaration.item, case_name, side, first_digests, first_outputs)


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


def _old_identity() -> Identity:
    lock = environment.read_lock(environment.lock_path("old"))
    settings = environment.read_settings()
    return Identity(
        lock_digest=lock.digest,
        python_version=lock.python,
        machine=lock.machine,
        settings_digest=settings.digest,
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write(path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))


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
    payload = {
        "archive": value_codec.label(data),
        "digests": asdict(digests),
        "error": None,
        "identity": _identity(side).as_dict(),
        "source": item.key,
    }
    _write_json(record_path(root, item, case, side), payload)
    return load(root, item, case, side)


def _store_unverified(root: Path, item_key: str, case: str, digests: Digests, error: str) -> Stored:
    item = _item(item_key)
    npz_file = archive_path(root, item, case, "old")
    npz_file.unlink(missing_ok=True)
    payload = {
        "archive": None,
        "digests": asdict(digests),
        "error": error,
        "identity": _identity("old").as_dict(),
        "source": item.key,
    }
    _write_json(record_path(root, item, case, "old"), payload)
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
        fields = DIGEST_FIELDS if side == "today" else ("texts", "prepare", "picker", "case")
        changed = [name for name in fields if getattr(record.digests, name) != getattr(expected_digests, name)]
        if changed:
            problems.append(f"outdated: {', '.join(changed)} digest changed")
    try:
        expected_identity = _old_identity() if side == "old" else environment.identity("test")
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
    """Renew the lock together with every stored value and every tolerance (DR-5).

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
    """Run the renewal command in a temporary environment built from the new lock (DR-5)."""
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.equivalence.reference_values",
        description="Stored reference values: renew the lock together with every value and tolerance.",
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
    parsed = parser.parse_args(argv)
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


if __name__ == "__main__":
    from hydro_fetch.equivalence.reference_values import main as _main

    sys.exit(_main())
