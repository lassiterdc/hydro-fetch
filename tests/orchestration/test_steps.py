"""The step command: how a step ends, what stops it, and the status of a run."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError, Problem, RetrievalError
from hydro_fetch.orchestration.steps import (
    ENDINGS,
    HALT,
    Call,
    Ending,
    Step,
    exit_status,
    main,
    read_endings,
    settle,
)
from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.record import lasting_digest, with_volatile

CALLS: list[Call] = []


class HaltingError(RetrievalError):
    halts = True


def works(call: Call) -> None:
    CALLS.append(call)


def breaks(call: Call) -> None:
    CALLS.append(call)
    errors = {
        "configuration": ConfigurationError([Problem("a", "is wrong", 1)]),
        "retrieval": RetrievalError("the source is away"),
        "halt": HaltingError("files changed: one.grib"),
        "other": KeyError("gone"),
    }
    raise errors[call.values["how"]]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    CALLS.clear()
    (tmp_path / ENDINGS).mkdir()
    return tmp_path


def ending(folder: Path, step: str) -> Path:
    return folder / ENDINGS / f"{step}.json"


def run(folder, step, function="works", after=(), waits=(), tries_left=0, **given) -> int:
    """Run a step through its command line, as the workflow file does."""
    work = {"label": step.split("-", 1)[1], "values": {}, "call": f"{__name__}:{function}", **given}
    return main(
        [step.split("-")[0], "--ending", str(ending(folder, step))]
        + ["--after", *(str(ending(folder, name)) for name in after)]
        + ["--waits", *(str(ending(folder, name)) for name in waits)]
        + ["--work", canonical_json(work), "--tries-left", str(tries_left)]
    )


def test_a_step_hands_over_what_stands_in_its_work(folder):
    given = {"target": "/p/day", "products": ["/p/before"], "units": ["a"], "cores": 2, "memory": 5, "held": []}
    assert run(folder, "make-day", **given) == 0
    assert len(CALLS) == 1 and CALLS[0] == Call("day", {}, "/p/day", ("/p/before",), ("a",), cores=2, memory=5)
    assert read_endings(folder)["make-day"].state == "done"


@pytest.mark.parametrize(("how", "status"), [("configuration", 1), ("retrieval", 2), ("other", 3)])
def test_a_failure_carries_the_status_of_its_error(folder, how, status):
    assert run(folder, "fetch-a", "breaks", values={"how": how}) == 0
    found = read_endings(folder)["fetch-a"]
    assert (found.state, found.status) == ("failed", status)
    assert not (folder / HALT).exists()


def test_only_the_last_try_writes_a_failure_and_no_further_one_starts(folder):
    assert run(folder, "fetch-a", "breaks", tries_left=1, values={"how": "retrieval"}) == 1
    assert not ending(folder, "fetch-a").exists()
    assert run(folder, "fetch-a", "breaks", tries_left=0, values={"how": "retrieval"}) == 0
    assert read_endings(folder)["fetch-a"].status == 2
    assert run(folder, "fetch-b", tries_left=-1) == 1
    assert not ending(folder, "fetch-b").exists() and len(CALLS) == 2


def test_what_needs_a_failed_step_calls_nothing_and_names_the_first_failure(folder):
    run(folder, "fetch-a", "breaks", values={"how": "retrieval"})
    CALLS.clear()
    run(folder, "make-one", after=["fetch-a"])
    run(folder, "make-two", after=["make-one"])
    assert CALLS == []
    for step in ("make-one", "make-two"):
        found = read_endings(folder)[step]
        assert (found.state, found.status, found.because_of) == ("not_possible", 0, "fetch-a")


def test_a_deletion_does_not_ask_how_the_readers_ended(folder):
    run(folder, "fetch-a", "breaks", values={"how": "retrieval"})
    run(folder, "delete-a", after=["fetch-a"])
    assert read_endings(folder)["delete-a"].state == "done"
    assert CALLS[-1].label == "a"


def test_a_download_does_not_start_after_a_failed_deletion(folder):
    run(folder, "delete-a", "breaks", values={"how": "other"})
    CALLS.clear()
    assert run(folder, "fetch-b", waits=["delete-a"]) == 1
    assert CALLS == [] and not ending(folder, "fetch-b").exists()


def test_a_changed_source_ends_the_run(folder):
    assert run(folder, "fetch-a", "breaks", tries_left=2, values={"how": "halt"}) == 0
    assert "one.grib" in json.loads((folder / HALT).read_text())["cause"]
    CALLS.clear()
    assert run(folder, "fetch-b") == 1
    assert CALLS == [] and not ending(folder, "fetch-b").exists()


def _held(tmp_path: Path) -> dict[str, str]:
    product, record = tmp_path / "held.nc", tmp_path / "held.nc.provenance.json"
    product.write_bytes(b"x")
    document = {"@context": ["c", {}], "@graph": [{"@id": "#action"}, {"@id": "./", "units": "mm"}]}
    record.write_text(json.dumps(document), encoding="utf-8")
    return {"product": str(product), "record": str(record), "digest": lasting_digest(record)}


@pytest.mark.parametrize("change", ["gone", "record changed", "record gone", "end written"])
def test_a_held_product_is_checked_when_the_step_starts(folder, change):
    held = _held(folder)
    record = Path(held["record"])
    document = json.loads(record.read_text())
    if change == "gone":
        Path(held["product"]).unlink()
    elif change == "record changed":
        document["@graph"][1]["units"] = "m"
        record.write_text(json.dumps(document))
    elif change == "record gone":
        record.unlink()
    else:
        record.write_text(json.dumps(with_volatile(document, {"run_end": "2020-01-01T00:00:00Z"})))
    run(folder, "make-day", held=[held])
    found = read_endings(folder)["make-day"]
    if change == "end written":
        assert found.state == "done" and len(CALLS) == 1
    else:
        assert (found.state, found.status) == ("failed", 3) and CALLS == []
        assert held["product"] in found.cause


STEPS = (
    Step("fetch-a", "fetch", "a", ()),
    Step("fetch-b", "fetch", "b", ()),
    Step("make-a", "make", "a", ("fetch-a",)),
    Step("make-b", "make", "b", ("fetch-b",)),
    Step("delete-b", "delete", "b", ("fetch-b", "make-b")),
    Step("fetch-c", "fetch", "c", ("delete-b",)),
)


def test_every_step_is_settled_in_one_of_the_five_states(folder):
    run(folder, "fetch-a", "breaks", values={"how": "retrieval"})
    run(folder, "make-a", after=["fetch-a"])
    run(folder, "fetch-b")
    ending(folder, "make-b").with_suffix(".started").write_text("then\n")  # killed
    found = {item.step: (item.state, item.status) for item in settle(folder, STEPS)}
    assert found == {
        "fetch-a": ("failed", 2),
        "make-a": ("not_possible", 0),
        "fetch-b": ("done", 0),
        "make-b": ("failed", 3),
        "delete-b": ("not_started", 0),
        "fetch-c": ("not_started", 0),
    }


def test_a_ready_step_without_an_ending_failed_unless_the_run_was_halted(folder):
    assert {item.step: item.state for item in settle(folder, STEPS)}["fetch-a"] == "failed"
    (folder / HALT).write_text("{}")
    assert {item.state for item in settle(folder, STEPS)} == {"not_started"}


def test_a_download_after_a_failed_deletion_is_not_started(folder):
    run(folder, "fetch-b")
    run(folder, "make-b", after=["fetch-b"])
    run(folder, "delete-b", "breaks", after=["fetch-b", "make-b"], values={"how": "other"})
    assert {item.step: item.state for item in settle(folder, STEPS)}["fetch-c"] == "not_started"


@pytest.mark.parametrize(("statuses", "status"), [((), 0), ((0, 0), 0), ((3, 2), 2), ((2, 1, 3), 1), ((0, 3), 3)])
def test_the_status_of_a_run(statuses, status):
    states = {0: "done"}
    assert exit_status(Ending(f"s{n}", states.get(s, "failed"), s) for n, s in enumerate(statuses)) == status
