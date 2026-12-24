"""The closed set of answers about a test, and the one outcome each combination gives."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from hydro_fetch.markers import promotable

AGREES = "agrees"
DIFFERS = "differs"
DIFFERS_MOVED = "differs, environment moved"
DIFFERS_SAME = "differs, same environment"
MISSING = "missing or raises"
NOT_OWED = "ruled wrong, not owed"
OWED = "ruled wrong, still owed"

#: The values each answer may take. None means the answer is left out.
ANSWERS: dict[str, tuple[Any, ...]] = {
    "subject_resolved": (True, False),
    "reference_singular": (True, False),
    "stored": (None, AGREES, DIFFERS_MOVED, DIFFERS_SAME),
    "independent": (None, AGREES, DIFFERS),
    "new": (AGREES, DIFFERS, MISSING),
    "ruling": (None, NOT_OWED, OWED),
}


class StoredValue(Protocol):
    """A value kept from an earlier run."""

    environment: str  # "same", "moved" or "uncharacterized"
    declaration_digest: str
    independent: StoredValue | None  # captured from the original script, without the lift

    def agrees(self, value: Any) -> bool: ...


@dataclass(frozen=True)
class Answers:
    subject_resolved: bool
    reference_singular: bool = True
    stored: str | None = None
    independent: str | None = None
    new: str = AGREES
    ruling: str | None = None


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


@promotable("equivalence")
def classify(answers: Answers) -> Outcome | None:
    """The outcome of a test, or None for a pass. The first condition that holds decides."""
    if not answers.subject_resolved:
        return void("the subject of the test could not be resolved")
    if not answers.reference_singular:
        return Outcome("REFERENCE-CHOICE")
    if answers.stored == DIFFERS_MOVED:
        return Outcome("ENVIRONMENT-DRIFT")
    if answers.stored == DIFFERS_SAME:
        return Outcome("ORACLE-UNSTABLE")
    if answers.independent == DIFFERS:
        return Blame("LIFT-WRONG", party="translation")
    if answers.new == AGREES:
        return None
    if answers.new == MISSING or answers.ruling is None:
        return Blame("NEW-WRONG", party="new code")
    if answers.ruling == NOT_OWED:
        return Blame("OLD-WRONG", party="old code")
    return Blame("OLD-WRONG-PRESERVED", party="old code")


class EquivalenceError(AssertionError):
    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome
        super().__init__(f"{outcome.name}: {outcome.cause}" if outcome.cause else outcome.name)


class VoidError(EquivalenceError):
    pass


class EnvironmentDriftError(EquivalenceError):
    pass


class OracleUnstableError(EquivalenceError):
    pass


class LiftWrongError(EquivalenceError):
    pass


class NewWrongError(EquivalenceError):
    pass


class OldWrongError(EquivalenceError):
    pass


class OldWrongPreservedError(EquivalenceError):
    pass


ERRORS: dict[str, type[EquivalenceError]] = {
    "VOID": VoidError,
    "ENVIRONMENT-DRIFT": EnvironmentDriftError,
    "ORACLE-UNSTABLE": OracleUnstableError,
    "LIFT-WRONG": LiftWrongError,
    "NEW-WRONG": NewWrongError,
    "OLD-WRONG": OldWrongError,
    "OLD-WRONG-PRESERVED": OldWrongPreservedError,
}
