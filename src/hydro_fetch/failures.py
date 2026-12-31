"""The three failure classes of the package and the exit status each carries.

The statuses follow caller actionability: a failure the user can remedy by changing an input is
configuration and exits 1, a failure of a source or of the way to it is retrieval and exits 2, and
a failure the data makes impossible is processing and exits 3.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

__all__ = ["ConfigurationError", "Problem", "ProcessingError", "RetrievalError"]


@dataclass(frozen=True)
class Problem:
    """One problem of a configuration: where it stands, what is wrong and the value received."""

    where: str
    message: str
    value: Any


class ConfigurationError(Exception):
    """A configuration the user can remedy by changing an input; exits with status 1."""

    exit_status = 1

    def __init__(self, problems: Sequence[Problem]) -> None:
        self.problems = tuple(problems)
        super().__init__(self.problems)

    def __str__(self) -> str:
        return "\n".join(f"{item.where}: {item.message} (got {item.value!r})" for item in self.problems)


class RetrievalError(Exception):
    """What a source or the way to it makes impossible; exits with status 2."""

    exit_status = 2
    halts = False


class ProcessingError(Exception):
    """What the data makes impossible; exits with status 3."""

    exit_status = 3
