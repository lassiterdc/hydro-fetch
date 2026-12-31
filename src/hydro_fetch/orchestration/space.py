"""The order of downloads that keeps the raw files within a limit in bytes.

Units are put in a row. A download waits for the deletion of earlier units, and only for those
whose every reader can end before this download starts. While the last download that has started
is the n-th of the row, the files on disk are at most the first n units without the ones the n-th
waited for. So the limit holds however the steps overlap, and no wait can be circular.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.orchestration.work import Work

__all__ = ["Order", "find_order"]


@dataclass(frozen=True)
class Order:
    """The row of units, the deletions each download waits for, and the most raw bytes at once."""

    units: tuple[str, ...]
    waits: Mapping[str, tuple[str, ...]]
    peak: int


class _Needs:
    """Which units a task needs, itself and through other tasks, and which a deletion needs."""

    def __init__(self, work: Work) -> None:
        self.size = {unit.name: unit.bytes for unit in work.units}
        self.of_task: dict[str, frozenset[str]] = {}
        self.readers: dict[str, list[str]] = {name: [] for name in self.size}
        deletion = {name: {name} for name in self.size}
        for task in work.tasks:
            needed = frozenset(task.units).union(*(self.of_task[name] for name in task.needs))
            self.of_task[task.name] = needed
            for unit in task.units:
                deletion[unit] |= needed
                self.readers[unit].append(task.name)
        # A unit can go once these units are there and its readers have ended.
        self.of_deletion = {name: frozenset(needed) for name, needed in deletion.items()}


def _closing(needs: _Needs, row: Sequence[str]) -> Iterator[tuple[str, list[str]]]:
    """Each unit of the row with the units that can go once it is there and its readers have ended."""
    missing = {name: len(needs.of_deletion[name]) for name in row}
    waiting: dict[str, list[str]] = defaultdict(list)
    for name in row:
        for unit in needs.of_deletion[name]:
            waiting[unit].append(name)
    for unit in row:
        for name in waiting[unit]:
            missing[name] -= 1
        yield unit, [name for name in waiting[unit] if not missing[name]]


def _row(needs: _Needs, tasks: Sequence[str]) -> list[str]:
    """The units in the order the tasks first need them."""
    row: dict[str, None] = {}
    for task in tasks:
        row.update(dict.fromkeys(sorted(needs.of_task[task] - row.keys())))
    return list(row)


def _smallest(needs: _Needs, row: Sequence[str]) -> int:
    """The smallest limit the row keeps within when every download waits for all it can."""
    most = present = 0
    for unit, closed in _closing(needs, row):
        present += needs.size[unit]
        most = max(most, present)
        present -= sum(needs.size[name] for name in closed)
    return most


def _groups(needs: _Needs, tasks: Sequence[str]) -> list[list[str]]:
    """The tasks, apart where they share no unit even through others: order does not matter there."""
    parent: dict[str, str] = {}

    def root(unit: str) -> str:
        while parent.setdefault(unit, unit) != unit:
            parent[unit] = parent[parent[unit]]
            unit = parent[unit]
        return unit

    reading = [task for task in tasks if needs.of_task[task]]
    for task in reading:
        first = root(min(needs.of_task[task]))
        for unit in needs.of_task[task]:
            parent[root(unit)] = first
    groups: dict[str, list[str]] = defaultdict(list)
    for task in reading:
        groups[root(min(needs.of_task[task]))].append(task)
    return list(groups.values())


def _greedy(needs: _Needs, tasks: Sequence[str]) -> list[str]:
    """Next always the task that leaves the fewest bytes, among those that read a unit on disk."""
    left = dict.fromkeys(tasks)
    fetched: set[str] = set()
    disk: set[str] = set()
    out: list[str] = []
    while left:
        near = {task for unit in disk for task in needs.readers[unit] if task in left}
        best: tuple[tuple[int, int, str], str] | None = None
        for task in near or [next(iter(left))]:
            new = needs.of_task[task] - fetched
            after = fetched | new
            closed = {name for name in disk | new if needs.of_deletion[name] <= after}
            added = sum(needs.size[name] for name in new)
            key = (added - sum(needs.size[name] for name in closed), added, task)
            if best is None or key < best[0]:
                best = key, task
        assert best is not None
        _, task = best
        fetched |= needs.of_task[task]
        disk = {name for name in disk | needs.of_task[task] if not needs.of_deletion[name] <= fetched}
        del left[task]
        out.append(task)
    return out


def find_order(work: Work, limit: int | None, stored: int = 0) -> Order:
    """Find a row of downloads that keeps within ``limit`` bytes, ``stored`` of them used already.

    Each group of tasks that share units is taken in the wanted order, and in the greedy one where
    that does not fit. Refuses when neither fits, and names the smallest limit found. A smaller one
    can exist where units are shared in a ring or a net. A run that keeps its raw files, or
    one without a limit, has no waits, and the total is stated as the most it can hold.
    """
    if work.keep_raw or limit is None:
        total = sum(unit.bytes for unit in work.units)
        return Order(tuple(unit.name for unit in work.units), {unit.name: () for unit in work.units}, total + stored)
    needs = _Needs(work)
    space = limit - stored
    row: list[str] = []
    for group in _groups(needs, [task.name for task in work.tasks]):
        wanted = _row(needs, group)
        if _smallest(needs, wanted) > space:
            greedy = _row(needs, _greedy(needs, group))
            wanted = min((wanted, greedy), key=lambda found: _smallest(needs, found))
        row += wanted
    there = set(row)
    row += [unit.name for unit in work.units if unit.name not in there]
    least = _smallest(needs, row)
    if least > space:
        message = f"no order of the downloads was found that keeps within the limit; {least + stored} bytes would do"
        raise ConfigurationError([Problem("raw_bytes", message, limit)])
    return Order(tuple(row), *_waits(needs, row, space, stored))


def _waits(needs: _Needs, row: Sequence[str], space: int, stored: int) -> tuple[dict[str, tuple[str, ...]], int]:
    """What each download waits for, and the most bytes on disk then.

    The oldest deletions that make enough room come first, so what a download waits for is the
    start of one list. A deletion comes after the downloads it needs, and so after all they waited
    for. Only the deletions that do not follow from another one are named.
    """
    waits: dict[str, tuple[str, ...]] = {}
    gone: list[str] = []
    freed = [0]  # freed[n]: the bytes of the first n deletions
    follows: list[int] = []  # follows[n]: how many deletions the n-th one follows
    length: dict[str, int] = {}
    total = peak = 0
    for unit, closed in _closing(needs, row):
        total += needs.size[unit]
        count = bisect_left(freed, total - space)
        peak = max(peak, total - freed[count])
        length[unit] = count
        place, settled = count, 0
        while place > settled:
            place -= 1
            settled = max(settled, follows[place])
        waits[unit] = tuple(gone[place:count])
        for name in closed:
            gone.append(name)
            freed.append(freed[-1] + needs.size[name])
            follows.append(max(length[other] for other in needs.of_deletion[name]))
    return waits, peak + stored
