"""The evidence each equivalence test carries, and the wrapper that decides its verdict.

A decorated test is the picker: it receives the finished legacy namespace and returns named outputs.
Its declaration prepares the old text and names its cases; the new side gets a fresh build of the same
case and returns named outputs in the same common form.

The order of checks is: citation digest; other legacy versions ruled out; settings; old side;
licences; today record; table entry; new side; comparison; rulings. One test with several outputs
gives the first outcome in the order VOID, ORACLE-UNSTABLE, LIFT-WRONG, NEW-WRONG,
OLD-WRONG-PRESERVED.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import functools
import inspect
import tempfile
import types
import unittest
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence import compare as compare_module
from hydro_fetch.equivalence import environment, licence, reference_values, rulings
from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import MANIFEST, parse_key, read_manifest
from hydro_fetch.equivalence.lift_runner import Declaration, run_lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.markers import promotable

EXTRACTION_METHODS = ("direct-import", "lifted")
OPERATION_CLASSES = ("elementwise", "reduction", "resampling", "mixed")
KNOWN_LIMITS = ("hand-typed-value", "chosen-span", "oracle-from-lift", "hand-declared-capability")
RULED_OUT = ("discard", "scope-out")
_DIGEST_FIELDS = ("texts", "prepare", "picker", "case", "environment")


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
        if self.reference_value is not None and not hasattr(self.reference_value, "agrees"):
            raise ValueError("reference_value must be None or a stored value")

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


def _chosen_case(declaration: Declaration, case: str | None) -> str:
    if case is not None:
        return case
    return next(iter(declaration.cases))


def _satisfies(spec: Any, value: Any) -> bool:
    try:
        if callable(spec):
            return bool(spec(value))
        return compare_module.compare({}, {"value": spec}, {"value": value}).agrees
    except Exception:
        return False


def _check_hand_worked(hand_worked: Any, outputs: Mapping[str, Any]) -> bool | None:
    """Whether the old side satisfies the declared hand-worked case, or None when none is declared."""
    if hand_worked is None:
        return None
    if callable(hand_worked):
        try:
            return bool(hand_worked(dict(outputs)))
        except Exception:
            return False
    if not isinstance(hand_worked, Mapping):
        raise TypeError("hand_worked must be None, a callable, or a mapping of output expectations")
    if not hand_worked:
        return None
    return all(name in outputs and _satisfies(spec, outputs[name]) for name, spec in hand_worked.items())


def _check_right(right: Any, output: str, value: Any) -> bool:
    """Whether one corrected output equals the right value worked out by hand in the test."""
    if right is None:
        return False
    if isinstance(right, Mapping):
        if output not in right:
            return False
        return _satisfies(right[output], value)
    if callable(right):
        try:
            return bool(right(output, value))
        except Exception:
            return False
    raise TypeError("right must be None, a mapping of output expectations, or a callable (output, value)")


def _stored_unstable(stored: report.StoredValue | None, old_value: Mapping[str, Any], digests: Any) -> bool:
    """Whether a stored today value differs from the live old side, ignoring invalid records.

    A stored value whose declaration digest or any other digest differs is outdated, not VOID: it
    is not used. A record that cannot be read or compared never stops the comparison.
    """
    if stored is None:
        return False
    if getattr(stored, "unverified", False):
        return False
    environment_name = getattr(stored, "environment", None)
    if environment_name is not None and environment_name != "same":
        return False
    recorded = getattr(stored, "digests", None)
    if recorded is not None:
        for name in _DIGEST_FIELDS:
            if getattr(recorded, name, None) != getattr(digests, name, None):
                return False
    else:
        declaration_digest = getattr(stored, "declaration_digest", None)
        if declaration_digest is not None and declaration_digest != digests.prepare:
            return False
    try:
        return not bool(stored.agrees(old_value))
    except Exception:
        return False


def _today_unstable(
    root: Path,
    evidence: Evidence,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str,
    old_value: Mapping[str, Any],
    digests: Any,
) -> bool:
    if _stored_unstable(evidence.reference_value, old_value, digests):
        return True
    try:
        return reference_values.oracle_unstable(root, declaration, picker, case, old_value)
    except Exception:
        return False


def _exact_agrees(name: str, old_value: Mapping[str, Any], new_value: Mapping[str, Any]) -> bool:
    comparison = compare_module.compare({}, {name: old_value[name]}, {name: new_value[name]})
    return comparison.agrees


def _stored_output(root: Path, item: str, case: str, output: str) -> bool:
    """Whether a stored old value of the item holds this output on this case.

    One item can have several declarations, each with its own cases and outputs. An entry that
    belongs to another of them is known by the value stored for it.
    """
    try:
        stored = reference_values.load(root, item, case, "old")
    except reference_values.ReferenceValueError:
        return False
    return output in (stored.outputs or {})


def _check_rulings(
    root: Path,
    files: Mapping[str, Any],
    rules: rulings.Rulings,
    declaration: Declaration,
    outputs: tuple[str, ...],
    cases: tuple[str, ...],
) -> None:
    """Validate every entry: its item exists, and this test supplies its output and cases."""
    for number, entry in enumerate(rules.entries, 1):
        where = f"{rules.path}: entry {number} ({entry.kind} {entry.item} {entry.output})"
        if entry.item == declaration.item:
            for case in entry.cases:
                if case in cases and entry.output in outputs:
                    continue
                if _stored_output(root, entry.item, case, entry.output):
                    continue
                if entry.output not in outputs:
                    raise rulings.RulingError(f"{where}: no output {entry.output!r} exists for {entry.item}")
                raise rulings.RulingError(f"{where}: no case {case!r} exists for {entry.item}")
        else:
            item = parse_key(entry.item)
            if [item.first, item.last] not in files.get(item.path, {}).get("items", []):
                raise rulings.RulingError(f"{where}: no item {entry.item!r} exists")


def _run(
    root: Path,
    files: Mapping[str, Any],
    evidence: Evidence,
    declaration: Declaration,
    new: Callable[[Any], Any],
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str | None,
    licences: Mapping[str, Any] | None,
    hand_worked: Any,
    right: Any,
    compare_override: Callable[[Any, Any], bool] | None,
) -> None:
    try:
        old = run_lift(root, declaration, picker, case=case)
    except Exception as error:
        if _new_code_missing(error):
            raise report.NewWrongError(report.Blame("NEW-WRONG", str(error), party="new code")) from error
        raise _void("the old side failed", error) from error
    case_name = _chosen_case(declaration, case)
    try:
        old_value = copy.deepcopy(old.outputs)
    except Exception as error:
        raise _void("the old value could not be copied", error) from error
    if not old_value:
        raise _void("the picker named no output")

    lift_answer = None
    checked = _check_hand_worked(hand_worked, old_value)
    if checked is not None:
        lift_answer = report.AGREES if checked else report.DIFFERS

    try:
        resolution = licence.resolve(root, declaration, picker, licences or {})
    except Exception as error:
        raise _void("the licences could not be resolved", error) from error
    if not resolution.holds:
        raise report.VoidError(report.void(resolution.cause or "a tolerance record does not hold"))

    today_unstable = _today_unstable(root, evidence, declaration, picker, case_name, old_value, old.digests)
    if today_unstable:
        raise report.OracleUnstableError(
            report.Outcome("ORACLE-UNSTABLE", "the valid today record differs from the live old value")
        )
    if lift_answer == report.DIFFERS:
        raise report.LiftWrongError(
            report.Blame("LIFT-WRONG", "the text fails its hand-worked case", party="translation")
        )

    try:
        registered = licence.new_code_registered(root, evidence.key)
    except Exception as error:
        raise _void("the table of new code cannot be read", error) from error
    if not registered:
        raise report.NotRegisteredError(
            report.Blame("NEW-WRONG", f"no table entry registers new code for {evidence.key}", party="new code")
        )

    failure: BaseException | None = None
    new_value: Any = None
    with tempfile.TemporaryDirectory() as folder:
        try:
            inputs = old.build(Path(folder))
        except Exception as error:
            raise _void("the inputs could not be built", error) from error
        try:
            new_value = new(inputs)
        except ImportError as error:
            if not _new_code_missing(error):
                raise _void("a library is missing", error) from error
            failure = error
        except Exception as error:
            failure = error
    if failure is None and not isinstance(new_value, Mapping):
        failure = TypeError(f"the new side must return a mapping of named outputs, not {type(new_value).__name__}")
    new_map: dict[str, Any] = {} if failure is not None else dict(new_value)

    try:
        comparison = compare_module.compare(resolution.licences, old_value, new_map)
    except Exception as error:
        raise _void("the comparison failed", error) from error
    agrees_by_name = {name: result.agrees and not result.inapplicable for name, result in comparison.outputs.items()}
    if compare_override is not None:
        for name in list(agrees_by_name):
            if not isinstance(resolution.licences.get(name), licence.Tolerance):
                try:
                    agrees_by_name[name] = agrees_by_name[name] and bool(
                        compare_override(old_value[name], new_map[name])
                    )
                except Exception as error:
                    raise _void("the comparison failed", error) from error

    rules = rulings.read(root)
    _check_rulings(root, files, rules, declaration, tuple(old_value), tuple(declaration.cases))

    answers: list[report.OutputAnswers] = []
    names = sorted(set(old_value) | set(new_map) | set(comparison.only_old) | set(comparison.only_new), key=str)
    for name in names:
        present_old = name in old_value
        present_new = failure is None and name in new_map
        if not present_old or not present_new:
            new_status = report.MISSING
        else:
            new_status = report.AGREES if agrees_by_name.get(name, False) else report.DIFFERS
        defect = next(
            (entry for entry in rules.for_output(declaration.item, name, case_name) if entry.kind == "defect"),
            None,
        )
        ruling = correction = None
        if defect is not None:
            if defect.decision == "kept":
                ruling = report.KEPT
                new_status = (
                    report.AGREES
                    if present_old and present_new and _exact_agrees(name, old_value, new_map)
                    else (report.MISSING if not present_old or not present_new else report.DIFFERS)
                )
            elif defect.decision == "corrected":
                ruling = report.CORRECTED
                is_right = present_new and _check_right(right, name, new_map[name])
                correction = report.RIGHT if is_right else report.WRONG
        answers.append(report.OutputAnswers(str(name), new_status, ruling, correction))

    result = report.Answers(True, True, None, None, tuple(answers))
    outcome = report.classify(result)
    if outcome is None:
        return
    if outcome.name == report.ACCEPTED:
        for name in report.accepted(result):
            report.record_correction(declaration.item, name, case_name)
        return
    if failure is not None and outcome.name == "NEW-WRONG":
        outcome = dataclasses.replace(outcome, cause=f"{type(failure).__name__}: {failure}")
    raise report.ERRORS[outcome.name](outcome) from failure


@promotable("equivalence")
def equivalence(
    evidence: Evidence,
    compare: Callable[[Any, Any], bool] | None = None,
    declaration: Declaration | None = None,
    new: Callable[[Any], Any] | None = None,
    verdicts: Mapping[str, str] | None = None,
    case: str | None = None,
    root: Path | None = None,
    *,
    licences: Mapping[str, Any] | None = None,
    hand_worked: Any = None,
    right: Any = None,
) -> Callable[[Callable[[Mapping[str, Any]], Mapping[str, Any]]], Callable[..., None]]:
    """Wrap a picker so that its test ends in one verdict.

    ``declaration`` prepares the old text; the decorated test function is the picker and turns the
    finished namespace into named outputs; ``new`` turns fresh built inputs into named outputs.
    ``verdicts`` maps item keys to register verdicts. ``licences`` maps each named output to its
    ``Exact()`` or ``Tolerance()`` licence; an output without one is Exact. ``hand_worked`` is the
    legacy text's hand-worked case (LIFT-WRONG when it fails), and ``right`` is the corrected
    output's hand-worked right value (used only for a ``corrected`` defect ruling). ``compare`` is
    an optional exact-value comparator retained for callers that pass one.
    """
    if declaration is None or new is None:
        raise TypeError("equivalence needs a declaration and a new side")
    if compare is not None and not callable(compare):
        raise TypeError("compare must be None or a callable")
    if not isinstance(declaration, Declaration) or not callable(declaration.prepare):
        raise TypeError("declaration must be a lift Declaration")

    def decorate(test: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> Callable[..., None]:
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
            settings = None
            try:
                settings = reference_values._calculation_settings(environment.current_name())
                settings.__enter__()
            except Exception as error:
                if settings is not None:
                    with contextlib.suppress(Exception):
                        settings.__exit__(None, None, None)
                raise _void("the calculation settings did not read back", error) from error
            try:
                _run(
                    repository,
                    files,
                    evidence,
                    declaration,
                    new,
                    test,
                    case,
                    licences,
                    hand_worked,
                    right,
                    compare,
                )
            finally:
                settings.__exit__(None, None, None)

        # functools.wraps carries the picker's ``__wrapped__``, so pytest would read the picker's
        # parameter (the finished namespace) as a fixture request. The wrapper takes no arguments.
        callable_wrapper: Any = wrapper
        callable_wrapper.__signature__ = inspect.Signature()
        return wrapper

    return decorate
