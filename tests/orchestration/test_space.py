"""The row of downloads and the waits that keep the raw files within a limit in bytes."""

from __future__ import annotations

import random
import re
from functools import cache

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.orchestration.space import find_order
from hydro_fetch.orchestration.work import Task, Unit, Work


def unit(name: str, size: int) -> Unit:
    return Unit(name=name, source="src", fetch="pkg.mod:fetch", delete="pkg.mod:delete", memory=1, size=size)


def task(name: str, units: tuple[str, ...] = (), needs: tuple[str, ...] = ()) -> Task:
    return Task(name=name, make="pkg.mod:make", product=f"/p/{name}", memory=1, units=units, needs=needs)


def least_found(work: Work) -> int:
    """The smallest limit the search reports, read from the refusal message at no limit at all."""
    with pytest.raises(ConfigurationError) as refused:
        find_order(work, -1)
    match = re.search(r"(\d+) bytes would do", str(refused.value))
    assert match is not None, str(refused.value)
    return int(match.group(1))


def smallest_limit(work: Work) -> int:
    """The smallest limit over every order of the tasks, worked out one task at a time."""
    names = [item.name for item in work.tasks]
    size = {item.name: item.bytes for item in work.units}
    of_task: dict[str, set[str]] = {}
    for item in work.tasks:
        of_task[item.name] = set(item.units).union(*(of_task[earlier] for earlier in item.needs))
    deletion = {item.name: {item.name} for item in work.units}
    for item in work.tasks:
        for name in item.units:
            deletion[name] |= of_task[item.name]
    full = (1 << len(names)) - 1

    @cache
    def best(mask: int) -> int:
        if mask == full:
            return 0
        got = set().union(*(of_task[names[i]] for i in range(len(names)) if mask >> i & 1)) if mask else set()
        disk = sum(size[name] for name in got if not deletion[name] <= got)
        most = 10**18
        for i in range(len(names)):
            if not mask >> i & 1:
                new = of_task[names[i]] - got
                most = min(most, max(disk + sum(size[name] for name in new), best(mask | 1 << i)))
        return most

    found = best(0)
    best.cache_clear()
    return found


def random_case(rng: random.Random, shape: str) -> Work:
    count = rng.randint(3, 8)
    if shape == "chain neighbours":
        units = [unit(f"u{i}", rng.randint(1, 9)) for i in range(count)]
        tasks = [task(f"t{i}", tuple(f"u{j}" for j in (i - 1, i, i + 1) if 0 <= j < count)) for i in range(count)]
    elif shape == "days and parts":
        units = [unit(f"d{i}", rng.randint(1, 9)) for i in range(count)]
        units += [unit(f"p{i}", rng.randint(1, 9)) for i in range(count // 3 + 1)]
        tasks = [task(f"t{i}", (f"d{i}", f"p{i // 3}")) for i in range(count)]
    else:
        units = [unit(f"u{i}", 1 if shape == "net equal" else rng.randint(1, 9)) for i in range(rng.randint(3, 7))]
        names = [item.name for item in units]
        tasks = [task(f"t{i}", tuple(rng.sample(names, rng.randint(1, 3)))) for i in range(count)]
    used = {name for item in tasks for name in item.units}
    return Work(tuple(item for item in units if item.name in used), tuple(tasks), False)


def test_three_days_each_pair_sharing_a_unit() -> None:
    work = Work(
        (unit("u1", 1), unit("u2", 1), unit("u3", 1)),
        (task("a", ("u1", "u2")), task("b", ("u2", "u3")), task("c", ("u1", "u3"))),
        False,
    )
    with pytest.raises(ConfigurationError) as refused:
        find_order(work, 2)
    assert "3 bytes would do" in str(refused.value)
    order = find_order(work, 3)
    assert sorted(order.units) == ["u1", "u2", "u3"]
    assert order.peak <= 3
    assert set(order.waits) == {"u1", "u2", "u3"}
    place = {name: position for position, name in enumerate(order.units)}
    for name, waits in order.waits.items():
        assert all(place[other] < place[name] for other in waits)


def test_stored_bytes_are_taken_off_the_limit() -> None:
    work = Work(
        (unit("u1", 1), unit("u2", 1), unit("u3", 1)),
        (task("a", ("u1", "u2")), task("b", ("u2", "u3")), task("c", ("u1", "u3"))),
        False,
    )
    with pytest.raises(ConfigurationError) as refused:
        find_order(work, 3, stored=1)
    assert "4 bytes would do" in str(refused.value)
    assert find_order(work, 4, stored=1).peak <= 4
    alone = Work((unit("u1", 4),), (), False)
    assert find_order(alone, 5, stored=1).peak == 5
    with pytest.raises(ConfigurationError) as refused:
        find_order(alone, 5, stored=2)
    assert "6 bytes would do" in str(refused.value)


def test_without_a_limit_no_download_waits() -> None:
    work = Work(
        (unit("u1", 2), unit("u2", 3), unit("u3", 5)),
        (task("a", ("u1",)), task("b", ("u2",)), task("c", ("u3",))),
        False,
    )
    order = find_order(work, None, stored=7)
    assert order.units == ("u1", "u2", "u3")
    assert all(waits == () for waits in order.waits.values())
    assert order.peak == 10 + 7


def test_keeping_raw_files_ignores_the_limit() -> None:
    work = Work(
        (unit("u1", 2), unit("u2", 3)),
        (task("a", ("u1",)), task("b", ("u2",))),
        True,
    )
    order = find_order(work, 1, stored=4)
    assert order.units == ("u1", "u2")
    assert all(waits == () for waits in order.waits.values())
    assert order.peak == 5 + 4


def test_a_unit_larger_than_the_limit_is_refused() -> None:
    with pytest.raises(ConfigurationError) as refused:
        find_order(Work((unit("big", 5),), (), False), 3)
    assert "5 bytes would do" in str(refused.value)


def test_only_waits_that_do_not_follow_from_another_are_named() -> None:
    work = Work(
        (unit("u1", 2), unit("u2", 2), unit("u3", 2)),
        (task("t1", ("u1",)), task("t2", ("u2",)), task("t3", ("u3",))),
        False,
    )
    order = find_order(work, 3)
    assert order.units == ("u1", "u2", "u3")
    assert order.waits == {"u1": (), "u2": ("u1",), "u3": ("u2",)}
    assert order.peak == 2


def test_random_overlaps_never_pass_the_limit() -> None:
    rng = random.Random(17)
    for shape in ("chain neighbours", "days and parts", "net equal", "net unequal"):
        for _ in range(15):
            work = random_case(rng, shape)
            if len(work.units) > 6:
                continue
            limit = least_found(work)
            order = find_order(work, limit)
            assert order.peak <= limit
            place = {name: position for position, name in enumerate(order.units)}
            size = {item.name: item.bytes for item in work.units}
            readers = {item.name: [t.name for t in work.tasks if item.name in t.units] for item in work.units}
            for _ in range(5):
                started: list[str] = []
                ended: set[str] = set()
                deleted: set[str] = set()
                while True:
                    actions = [
                        ("f", name) for name in order.units if name not in started and set(order.waits[name]) <= deleted
                    ]
                    actions += [
                        ("t", item.name)
                        for item in work.tasks
                        if item.name not in ended and set(item.units) <= set(started) and set(item.needs) <= ended
                    ]
                    actions += [("d", name) for name in started if name not in deleted and set(readers[name]) <= ended]
                    if not actions:
                        break
                    kind, name = rng.choice(actions)
                    if kind == "f":
                        started.append(name)
                        on_disk = sum(size[other] for other in started if other not in deleted)
                        assert on_disk <= limit
                    elif kind == "t":
                        ended.add(name)
                    else:
                        deleted.add(name)
                assert set(started) == set(order.units)
                assert ended == {item.name for item in work.tasks}
                assert deleted == set(order.units)
                assert all(place[other] < place[name] for name, waits in order.waits.items() for other in waits)


def test_the_search_misses_only_where_the_table_says() -> None:
    rng = random.Random(1)
    for shape in ("chain neighbours", "days and parts", "net equal", "net unequal"):
        missed = 0
        worst = 1.0
        for _ in range(400):
            work = random_case(rng, shape)
            found = least_found(work)
            exact = smallest_limit(work)
            assert found >= exact
            assert find_order(work, found).peak <= found
            if found > exact:
                missed += 1
                worst = max(worst, found / exact)
        if shape.startswith("net"):
            assert missed > 0, shape
        else:
            assert missed == 0, shape
        assert worst <= 1.50, (shape, worst)


def test_ten_years_of_days_with_neighbours_name_few_waits() -> None:
    days = 3650
    units = [unit(f"d{i}", 500) for i in range(days)]
    units += [unit(f"p{i}", 300) for i in range(days // 6 + 1)]
    tasks = [
        task(f"t{i}", tuple(f"d{j}" for j in (i - 1, i, i + 1) if 0 <= j < days) + (f"p{i // 6}",)) for i in range(days)
    ]
    order = find_order(Work(tuple(units), tuple(tasks), False), 2500)
    assert order.peak <= 2500
    assert max(len(waits) for waits in order.waits.values()) <= 3
