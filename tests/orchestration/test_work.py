"""The data of a run: units, tasks, held products and the checks over them."""

from __future__ import annotations

import dataclasses

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.orchestration.work import Held, Task, Unit, Work, megabytes, requests_of


def unit(name: str = "u1", **fields) -> Unit:
    given = {"source": "src", "fetch": "pkg.mod:fetch", "delete": "pkg.mod:delete", "memory": 1000, "size": 10}
    given.update(fields)
    return Unit(name=name, **given)


def task(name: str = "t1", **fields) -> Task:
    given = {"make": "pkg.mod:make", "product": f"/p/{name}", "memory": 2000}
    given.update(fields)
    return Task(name=name, **given)


def test_megabytes_rounds_up_to_whole_megabytes() -> None:
    assert megabytes(1_000_000) == 1
    assert megabytes(1_001_000) == 2
    assert megabytes(1) == 1
    assert megabytes(2_000_000) == 2


def test_requests_of_names_the_source() -> None:
    assert requests_of("mrms") == "requests_mrms"


def test_a_unit_states_its_own_bytes_and_defaults() -> None:
    stated = unit(size=10, bound=99)
    assert stated.bytes == 10
    assert unit(size=None, bound=99).bytes == 99
    assert Unit("u", "s", "a:b", "a:b", 1, size=1).requests == 1
    assert Unit("u", "s", "a:b", "a:b", 1, size=1).cores == 1
    assert Unit("u", "s", "a:b", "a:b", 1, size=1).repeats == 0
    assert Unit("u", "s", "a:b", "a:b", 1, size=1).values == {}
    unstated = Unit("u", "s", "a:b", "a:b", 1)
    with pytest.raises(ValueError, match="neither a size nor a bound"):
        _ = unstated.bytes


def test_the_four_types_are_frozen() -> None:
    given = unit()
    with pytest.raises(dataclasses.FrozenInstanceError):
        given.name = "other"  # type: ignore[misc]
    made = task(units=("u1",))
    with pytest.raises(dataclasses.FrozenInstanceError):
        made.name = "other"  # type: ignore[misc]
    held = Held(product="/p/a", record="/r/a.json", digest="0" * 64)
    with pytest.raises(dataclasses.FrozenInstanceError):
        held.digest = "1" * 64  # type: ignore[misc]
    work = Work((given,), (made,), False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        work.keep_raw = True  # type: ignore[misc]


def test_work_accepts_references_in_order_and_held_products() -> None:
    held = Held(product="/held/a.nc", record="/held/a.json", digest="0" * 64)
    first = task("first", units=("u1",), held=(held,))
    second = task("second", units=("u2",), needs=("first",))
    work = Work((unit("u1"), unit("u2")), (first, second), False)
    assert [item.name for item in work.units] == ["u1", "u2"]
    assert [item.name for item in work.tasks] == ["first", "second"]


def test_work_refuses_with_every_problem_at_once() -> None:
    bad = (
        unit("bad name!", source="not-a-source", fetch="no path", delete="pkg:delete", memory=0, size=-1),
        unit("dup"),
        unit("dup"),
    )
    good = unit("fine")
    bad_tasks = (
        Task("t1", "bad call", "/p/t1", 1, units=("absent",), needs=("later",), cores=0, repeats=-1),
        task("later", units=("fine",)),
    )
    with pytest.raises(ConfigurationError) as caught:
        Work((bad[0], good, *bad[1:]), (*bad_tasks,), False)
    places = {problem.where for problem in caught.value.problems}
    assert places == {
        "units.bad name!",
        "units.bad name!.source",
        "units.bad name!.memory",
        "units.dup",
        "tasks.t1",
        "tasks.t1.cores",
        "tasks.t1.repeats",
        "tasks.t1.units",
        "tasks.t1.needs",
    }
    assert len(caught.value.problems) == 11


def test_a_unit_without_size_and_bound_is_refused() -> None:
    for keep_raw in (False, True):
        with pytest.raises(ConfigurationError) as caught:
            Work((Unit("u1", "src", "a:b", "a:b", 1),), (), keep_raw)
        assert [problem.where for problem in caught.value.problems] == ["units.u1"]
