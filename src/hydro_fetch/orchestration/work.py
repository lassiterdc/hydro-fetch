"""What a run has to do, as plain data: units to retrieve, products to make, products held.

Whoever plans a run fills these in. Nothing here knows a product, a source or a region: a label is
a label, and the function that does the work is named by its import path.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from hydro_fetch.failures import ConfigurationError, Problem

__all__ = ["Held", "Task", "Unit", "Work", "megabytes", "requests_of"]

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_SOURCE = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")
_CALL = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_]\w*\Z")


def megabytes(memory: int) -> int:
    """The megabytes a step asks Snakemake for, never less than it needs."""
    return -(-memory // 10**6)


def requests_of(source: str) -> str:
    """The name under which the simultaneous requests to a source are counted."""
    return f"requests_{source}"


@dataclass(frozen=True)
class Unit:
    """One unit of retrieval. ``size`` is what the source states, ``bound`` what a person states instead."""

    name: str
    source: str
    fetch: str
    delete: str
    memory: int
    values: Mapping[str, Any] = field(default_factory=dict)
    size: int | None = None
    bound: int | None = None
    requests: int = 1
    cores: int = 1
    repeats: int = 0

    @property
    def bytes(self) -> int:
        """The most bytes this unit may have on disk."""
        stated = self.size if self.size is not None else self.bound
        if stated is None:
            raise ValueError(f"unit {self.name} states neither a size nor a bound")
        return stated


@dataclass(frozen=True)
class Held:
    """A product that is in a store already, its record, and the digest the record had when it was judged."""

    product: str
    record: str
    digest: str


@dataclass(frozen=True)
class Task:
    """One product of one day: the units it reads, the tasks it needs and the held products it reads."""

    name: str
    make: str
    product: str
    memory: int
    values: Mapping[str, Any] = field(default_factory=dict)
    units: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    held: tuple[Held, ...] = ()
    cores: int = 1
    repeats: int = 0


@dataclass(frozen=True)
class Work:
    """The work of one run. Tasks stand in the order they are wanted, each after the tasks it needs."""

    units: tuple[Unit, ...]
    tasks: tuple[Task, ...]
    keep_raw: bool

    def __post_init__(self) -> None:
        problems: list[Problem] = []
        units: set[str] = set()
        spoken: set[str] = set()
        for item in (*self.units, *self.tasks):
            kind = "units" if isinstance(item, Unit) else "tasks"
            where = f"{kind}.{item.name}"
            if not _NAME.match(item.name):
                problems.append(Problem(where, "a name is made of letters, digits, hyphen and underscore", item.name))
            if where in spoken:
                problems.append(Problem(where, "two entries have this name", item.name))
            spoken.add(where)
            for field_name in ("memory", "cores"):
                if getattr(item, field_name) < 1:
                    problems.append(
                        Problem(f"{where}.{field_name}", "must be stated and positive", getattr(item, field_name))
                    )
            if item.repeats < 0:
                problems.append(Problem(f"{where}.repeats", "is not negative", item.repeats))
            calls = (item.fetch, item.delete) if isinstance(item, Unit) else (item.make,)
            for call in calls:
                if not _CALL.match(call):
                    problems.append(Problem(where, "a function is named as package.module:function", call))
        for unit in self.units:
            units.add(unit.name)
            if not _SOURCE.match(unit.source):
                problems.append(Problem(f"units.{unit.name}.source", "is letters, digits and underscore", unit.source))
            if unit.requests < 1:
                problems.append(Problem(f"units.{unit.name}.requests", "is at least one", unit.requests))
            stated = unit.size if unit.size is not None else unit.bound
            if stated is None:
                problems.append(Problem(f"units.{unit.name}", "the source states no size, so a bound is needed", None))
            elif stated < 0:
                problems.append(Problem(f"units.{unit.name}", "a size is not negative", stated))
        made: set[str] = set()
        for task in self.tasks:
            for name in task.units:
                if name not in units:
                    problems.append(Problem(f"tasks.{task.name}.units", "no such unit", name))
            for name in task.needs:
                if name not in made:
                    problems.append(Problem(f"tasks.{task.name}.needs", "no such task before this one", name))
            made.add(task.name)
        if problems:
            raise ConfigurationError(problems)
