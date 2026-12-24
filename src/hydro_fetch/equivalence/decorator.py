"""The evidence each equivalence test carries, and the wrapper that decides its verdict.

A decorated test returns ``(old, new, reshape)``: an ``OldSide``, a function of the loaded inputs that
gives the new value, and a function that brings either value to a common form.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import inspect
import types
import unittest
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import MANIFEST, parse_key, read_manifest
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.markers import promotable

EXTRACTION_METHODS = ("direct-import", "lifted")
OPERATION_CLASSES = ("elementwise", "reduction", "resampling", "mixed")
KNOWN_LIMITS = ("hand-typed-value", "chosen-span", "oracle-from-lift", "hand-declared-capability")
RULED_OUT = ("discard", "scope-out")


@dataclass(frozen=True)
class Evidence:
    """What a test records about the legacy code it compares against. Every field is required."""

    path: str
    start_line: int
    end_line: int
    segment_digest: str
    extraction_method: str
    operation_class: str
    rejected_arms: RejectedArms
    reference_value: report.StoredValue | None
    known_limits: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.extraction_method not in EXTRACTION_METHODS:
            raise ValueError(f"unknown extraction_method {self.extraction_method!r}")
        if self.operation_class not in OPERATION_CLASSES:
            raise ValueError(f"unknown operation_class {self.operation_class!r}")
        if unknown := [limit for limit in self.known_limits if limit not in KNOWN_LIMITS]:
            raise ValueError(f"unknown known_limits {unknown}")
        if not isinstance(self.rejected_arms, RejectedArms):
            raise ValueError("rejected_arms must be a RejectedArms")
        stored = ("agrees", "environment", "declaration_digest", "independent")
        if self.reference_value is not None and not all(hasattr(self.reference_value, name) for name in stored):
            raise ValueError("reference_value must be None or a stored value")
        inner = getattr(self.reference_value, "independent", None)
        if inner is not None and not all(hasattr(inner, name) for name in stored[:3]):
            raise ValueError("reference_value.independent must be None or a stored value")

    @property
    def key(self) -> str:
        return f"{self.path}:{self.start_line}-{self.end_line}"


def _repository(function: Callable[..., Any]) -> Path:
    for folder in Path(inspect.getfile(function)).resolve().parents:
        if (folder / MANIFEST).is_file():
            return folder
    raise ValueError(f"no folder above {function.__qualname__} holds {MANIFEST}")


def _new_code_missing(error: BaseException) -> bool:
    if isinstance(error, ImportError):
        return (error.name or "").split(".")[0] == "hydro_fetch"
    if isinstance(error, AttributeError):
        owner = getattr(error, "obj", None)
        if isinstance(owner, types.ModuleType):
            module = owner.__name__
        else:
            module = getattr(owner, "__module__", None) or type(owner).__module__
        return str(module).split(".")[0] == "hydro_fetch"
    return False


def _void(cause: str, error: BaseException | None = None) -> report.EquivalenceError:
    detail = f"{cause}: {type(error).__name__}: {error}" if error else cause
    return report.VoidError(report.void(detail))


def _citation(root: Path, evidence: Evidence) -> None:
    try:
        data = cut_range(root, evidence.path, evidence.start_line, evidence.end_line)
    except (ValueError, OSError) as error:
        raise _void("the citation cannot be cut", error) from error
    if label(RULE, data) != evidence.segment_digest:
        raise _void(f"the cited lines {evidence.key} no longer have the recorded digest")


def _run(evidence: Evidence, compare, ruling: str | None, body: Callable[[], Any]) -> None:
    try:
        old, new, reshape = body()
    except Exception as error:
        if _new_code_missing(error):
            raise report.NewWrongError(report.Blame("NEW-WRONG", str(error), party="new code")) from error
        raise _void("the old side failed", error) from error
    stored = evidence.reference_value
    independent = stored.independent if stored is not None else None
    for value in (stored, independent):
        if value is not None and value.declaration_digest != old.digest:
            raise _void("declaration changed since the stored value was captured")
    try:
        old_value = copy.deepcopy(old.value)
        inputs = old.load()
    except Exception as error:
        raise _void("the old value or the inputs could not be copied", error) from error
    failure = new_value = None
    try:
        new_value = new(inputs)
    except ImportError as error:
        if not _new_code_missing(error):
            raise _void("a library is missing", error) from error
        failure = error
    except Exception as error:
        failure = error
    answered = report.MISSING
    stored_answer = independent_answer = None
    try:
        if stored is not None and stored.environment != "uncharacterized":
            if stored.agrees(old_value):
                stored_answer = report.AGREES
            else:
                moved = stored.environment == "moved"
                stored_answer = report.DIFFERS_MOVED if moved else report.DIFFERS_SAME
        if independent is not None and independent.environment == "same":
            independent_answer = report.AGREES if independent.agrees(old_value) else report.DIFFERS
        if failure is None:
            agreed = compare(reshape(old_value), reshape(new_value))
            answered = report.AGREES if agreed else report.DIFFERS
    except Exception as error:
        raise _void("reshape or comparison failed", error) from error
    outcome = report.classify(report.Answers(True, True, stored_answer, independent_answer, answered, ruling))
    if outcome is None:
        return
    if failure is not None and outcome.name == "NEW-WRONG":
        outcome = dataclasses.replace(outcome, cause=f"{type(failure).__name__}: {failure}")
    raise report.ERRORS[outcome.name](outcome) from failure


@promotable("equivalence")
def equivalence(
    evidence: Evidence,
    compare: Callable[[Any, Any], bool],
    verdicts: Mapping[str, str] | None = None,
    ruling: str | None = None,
    root: Path | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., None]]:
    """Wrap a test so that it ends in one verdict.

    `verdicts` maps item keys to register verdicts. `ruling` is None, or says that the old behaviour is
    ruled wrong and whether the new code still owes it.
    """
    if ruling not in report.ANSWERS["ruling"]:
        raise ValueError(f"unknown ruling {ruling!r}")

    def decorate(test: Callable[..., Any]) -> Callable[..., None]:
        repository = root or _repository(test)
        files = read_manifest(repository)["files"]
        for name in (evidence.key, *evidence.rejected_arms.keys):
            item = parse_key(name)
            if [item.first, item.last] not in files.get(item.path, {}).get("items", []):
                raise ValueError(f"{name} is not an item of the manifest")

        @functools.wraps(test)
        def wrapper(*args: Any, **kwargs: Any) -> None:
            _citation(repository, evidence)
            unruled = [key for key in evidence.rejected_arms.keys if (verdicts or {}).get(key) not in RULED_OUT]
            if unruled:
                raise unittest.SkipTest(
                    f"other versions of {evidence.rejected_arms.capability} have no discard or "
                    f"scope-out verdict: {', '.join(unruled)}"
                )
            _run(evidence, compare, ruling, lambda: test(*args, **kwargs))

        return wrapper

    return decorate
