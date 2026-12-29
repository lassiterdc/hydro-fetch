"""The closed set of answers about a test, and the one outcome each combination gives.

The outcomes are VOID, REFERENCE-CHOICE, ORACLE-UNSTABLE, LIFT-WRONG, NEW-WRONG, OLD-WRONG and
OLD-WRONG-PRESERVED. ``OLD-WRONG`` is an accepted correction of one named output on named cases:
the test passes and the correction is counted. Every other failure outcome raises its error class.
Several outputs give one outcome: the first in the order VOID, ORACLE-UNSTABLE, LIFT-WRONG,
NEW-WRONG, OLD-WRONG-PRESERVED.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from hydro_fetch.markers import promotable

AGREES = "agrees"
DIFFERS = "differs"
MISSING = "missing or raises"
KEPT = "kept"
CORRECTED = "corrected"
RIGHT = "right"
WRONG = "wrong"
ACCEPTED = "OLD-WRONG"

#: The values each answer may take. None means the answer is left out.
ANSWERS: dict[str, tuple[Any, ...]] = {
    "subject_resolved": (True, False),
    "reference_singular": (True, False),
    "stored": (None, AGREES, DIFFERS),
    "lift": (None, AGREES, DIFFERS),
    "new": (AGREES, DIFFERS, MISSING),
    "ruling": (None, KEPT, CORRECTED),
    "correction": (None, RIGHT, WRONG),
}

#: The failure outcomes among several outputs, in the order that decides the one outcome.
OUTCOME_ORDER = ("VOID", "ORACLE-UNSTABLE", "LIFT-WRONG", "NEW-WRONG", "OLD-WRONG-PRESERVED")


class StoredValue(Protocol):
    """A value kept from an earlier run."""

    def agrees(self, value: Any) -> bool: ...


@dataclass(frozen=True)
class OutputAnswers:
    """What comparing and ruling found for one named output."""

    output: str
    new: str = AGREES
    ruling: str | None = None
    correction: str | None = None

    def __post_init__(self) -> None:
        if self.new not in ANSWERS["new"]:
            raise ValueError(f"unknown new answer {self.new!r}")
        if self.ruling not in ANSWERS["ruling"]:
            raise ValueError(f"unknown ruling {self.ruling!r}")
        if self.correction not in ANSWERS["correction"]:
            raise ValueError(f"unknown correction answer {self.correction!r}")


@dataclass(frozen=True)
class Answers:
    """The answers that decide a test's one outcome."""

    subject_resolved: bool = True
    reference_singular: bool = True
    stored: str | None = None
    lift: str | None = None
    outputs: tuple[OutputAnswers, ...] = ()

    def __post_init__(self) -> None:
        if self.subject_resolved not in ANSWERS["subject_resolved"]:
            raise ValueError(f"unknown subject_resolved answer {self.subject_resolved!r}")
        if self.reference_singular not in ANSWERS["reference_singular"]:
            raise ValueError(f"unknown reference_singular answer {self.reference_singular!r}")
        if self.stored not in ANSWERS["stored"]:
            raise ValueError(f"unknown stored answer {self.stored!r}")
        if self.lift not in ANSWERS["lift"]:
            raise ValueError(f"unknown lift answer {self.lift!r}")


@dataclass(frozen=True)
class Outcome:
    """An outcome that blames nobody."""

    name: str
    cause: str = ""


@dataclass(frozen=True)
class Blame(Outcome):
    party: str = ""


def void(cause: str) -> Outcome:
    return Outcome("VOID", cause)


def _output_outcome(answer: OutputAnswers) -> Outcome | None:
    """The outcome of one named output, or None for a pass (including an accepted correction)."""
    if answer.new == MISSING:
        return Blame("NEW-WRONG", f"output {answer.output} is missing or raises", party="new code")
    if answer.ruling == KEPT:
        if answer.new == AGREES:
            return None
        return Blame(
            "OLD-WRONG-PRESERVED", f"output {answer.output} differs and the old result is kept", party="old code"
        )
    if answer.ruling == CORRECTED:
        if answer.correction != RIGHT:
            return Blame("NEW-WRONG", f"output {answer.output}: the correction is wrong", party="new code")
        if answer.new == DIFFERS:
            return Blame(
                "OLD-WRONG", f"output {answer.output} differs from the old code and was corrected", party="old code"
            )
        return None
    if answer.new == AGREES:
        return None
    return Blame("NEW-WRONG", f"output {answer.output} differs", party="new code")


def accepted(answers: Answers) -> tuple[str, ...]:
    """The named outputs whose corrected difference was accepted."""
    found = []
    for answer in answers.outputs:
        outcome = _output_outcome(answer)
        if outcome is not None and outcome.name == ACCEPTED:
            found.append(answer.output)
    return tuple(found)


@promotable("equivalence")
def classify(answers: Answers) -> Outcome | None:
    """The outcome of a test, or None for a pass. The first condition that holds decides."""
    if not answers.subject_resolved:
        return void("the subject of the test could not be resolved")
    if not answers.reference_singular:
        return Outcome("REFERENCE-CHOICE")
    if answers.stored == DIFFERS:
        return Outcome("ORACLE-UNSTABLE", "the valid today record differs from the live old value")
    if answers.lift == DIFFERS:
        return Blame("LIFT-WRONG", "the text fails its hand-worked case", party="translation")
    outcomes = [(answer.output, _output_outcome(answer)) for answer in answers.outputs]
    for name in ("NEW-WRONG", "OLD-WRONG-PRESERVED"):
        matching = [(output, outcome) for output, outcome in outcomes if outcome is not None and outcome.name == name]
        if matching:
            cause = "; ".join(outcome.cause for _, outcome in matching)
            party = "new code" if name == "NEW-WRONG" else "old code"
            return Blame(name, cause, party=party)
    corrected = tuple(output for output, outcome in outcomes if outcome is not None and outcome.name == ACCEPTED)
    if corrected:
        return Blame(ACCEPTED, "accepted correction of " + ", ".join(corrected), party="old code")
    return None


class EquivalenceError(AssertionError):
    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome
        super().__init__(f"{outcome.name}: {outcome.cause}" if outcome.cause else outcome.name)


class VoidError(EquivalenceError):
    pass


class ReferenceChoiceError(EquivalenceError):
    pass


class OracleUnstableError(EquivalenceError):
    pass


class LiftWrongError(EquivalenceError):
    pass


class NewWrongError(EquivalenceError):
    pass


class NotRegisteredError(NewWrongError):
    """No table entry registers new code for the item; the only outcome that may wait."""


class OldWrongPreservedError(EquivalenceError):
    pass


ERRORS: dict[str, type[EquivalenceError]] = {
    "VOID": VoidError,
    "REFERENCE-CHOICE": ReferenceChoiceError,
    "ORACLE-UNSTABLE": OracleUnstableError,
    "LIFT-WRONG": LiftWrongError,
    "NEW-WRONG": NewWrongError,
    "OLD-WRONG-PRESERVED": OldWrongPreservedError,
}


@dataclass(frozen=True)
class Correction:
    """One accepted correction of a named output on one case."""

    item: str
    output: str
    case: str


_ACCEPTED_CORRECTIONS: list[Correction] = []


def record_correction(item: str, output: str, case: str) -> Correction:
    """Count one accepted correction, as the run report reads them."""
    correction = Correction(item, output, case)
    _ACCEPTED_CORRECTIONS.append(correction)
    return correction


def accepted_corrections() -> tuple[Correction, ...]:
    """Every correction accepted in this process since the last clear."""
    return tuple(_ACCEPTED_CORRECTIONS)


def clear_accepted_corrections() -> None:
    """Forget the corrections counted so far."""
    _ACCEPTED_CORRECTIONS.clear()
