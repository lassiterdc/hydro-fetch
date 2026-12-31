"""Review checks of the row of downloads, on cases where tasks also read units through other tasks."""

from __future__ import annotations

import itertools
import random

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.orchestration.space import find_order
from hydro_fetch.orchestration.work import Task, Unit, Work


def random_work(rng: random.Random) -> Work:
    names = [f"u{i}" for i in range(rng.randint(1, 6))]
    units = tuple(Unit(name, "src", "pkg.mod:fetch", "pkg.mod:delete", 1, size=rng.randint(0, 9)) for name in names)
    tasks: list[Task] = []
    for i in range(rng.randint(1, 7)):
        tasks.append(
            Task(
                f"t{i}",
                "pkg.mod:make",
                f"/p/{i}",
                1,
                units=tuple(rng.sample(names, rng.randint(0, min(2, len(names))))),
                needs=tuple(t.name for t in tasks if rng.random() < 0.25),
            )
        )
    return Work(units, tuple(tasks), False)


def readers_of(work: Work) -> dict[str, set[str]]:
    return {unit.name: {task.name for task in work.tasks if unit.name in task.units} for unit in work.units}


def named_limit(work: Work, stored: int) -> int:
    """The limit a refusal names."""
    with pytest.raises(ConfigurationError) as refused:
        find_order(work, -1, stored)
    return int(str(refused.value).split(" bytes would do")[0].rsplit(" ", 1)[1])


def least_of_all_rows(work: Work) -> int:
    """The smallest limit over every row of units, found without the code under test."""
    of_task: dict[str, set[str]] = {}
    for task in work.tasks:
        of_task[task.name] = set(task.units).union(*(of_task[name] for name in task.needs))
    deletion = {name: {name}.union(*(of_task[task] for task in readers)) for name, readers in readers_of(work).items()}
    size = {unit.name: unit.bytes for unit in work.units}
    best = None
    for row in itertools.permutations(size):
        there: set[str] = set()
        most = 0
        for name in row:
            there.add(name)
            gone = {other for other in there - {name} if deletion[other] <= there - {name}}
            most = max(most, sum(size[other] for other in there - gone))
        best = most if best is None else min(best, most)
    assert best is not None
    return best


def test_random_runs_with_needed_tasks_keep_within_the_limit() -> None:
    rng = random.Random(5)
    for _ in range(400):
        work = random_work(rng)
        stored = rng.randint(0, 3)
        limit = named_limit(work, stored)
        assert limit - stored >= least_of_all_rows(work)
        limit += rng.choice((0, 0, 4))
        order = find_order(work, limit, stored)
        assert order.peak <= limit
        size = {unit.name: unit.bytes for unit in work.units}
        readers = readers_of(work)
        for _ in range(5):
            started: set[str] = set()
            ended: set[str] = set()
            deleted: set[str] = set()
            while True:
                actions = [("f", n) for n in order.units if n not in started and set(order.waits[n]) <= deleted]
                actions += [
                    ("t", t.name)
                    for t in work.tasks
                    if t.name not in ended and set(t.units) <= started and set(t.needs) <= ended
                ]
                actions += [("d", n) for n in sorted(started - deleted) if readers[n] <= ended]
                if not actions:
                    break
                kind, name = rng.choice(actions)
                {"f": started, "t": ended, "d": deleted}[kind].add(name)
                assert sum(size[n] for n in started - deleted) + stored <= order.peak
            assert started == deleted == set(size)
            assert ended == {t.name for t in work.tasks}


def test_no_named_wait_follows_from_another() -> None:
    rng = random.Random(6)
    for _ in range(400):
        work = random_work(rng)
        order = find_order(work, named_limit(work, 0))
        of_task: dict[str, set[str]] = {}
        for task in work.tasks:
            of_task[task.name] = set(task.units).union(*(of_task[name] for name in task.needs))
        readers = readers_of(work)
        before: dict[str, set[str]] = {}  # the deletions that have ended when a download starts
        after: dict[str, set[str]] = {}  # the deletions that have ended when a deletion starts
        for name in order.units:
            for waited in order.waits[name]:
                needed = {waited}.union(*(of_task[task] for task in readers[waited]))
                after[waited] = set().union(*(before[unit] for unit in needed))
            before[name] = set().union(*({waited} | after[waited] for waited in order.waits[name]))
            for waited in order.waits[name]:
                assert not any(waited in after[other] for other in order.waits[name])


def test_no_units_leaves_only_the_stored_bytes() -> None:
    empty = Work((), (), False)
    assert find_order(empty, 3, stored=3).peak == 3
    with pytest.raises(ConfigurationError) as refused:
        find_order(empty, 2, stored=3)
    assert "3 bytes would do" in str(refused.value)
