"""The text of the workflow file: the same for the same inputs, and made of the data alone."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from hydro_fetch.orchestration.graph import write_workflow
from hydro_fetch.orchestration.space import find_order
from hydro_fetch.orchestration.work import Held, Task, Unit, Work

EXAMPLE = Path(__file__).with_name("example.smk")


def work(source="radar", a="day1", b="day2", held="day0", keep_raw=False, setting="mean") -> Work:
    fetch = {"source": source, "fetch": "pkg.source:fetch", "delete": "pkg.source:delete", "memory": 200_000_000}
    make = {"make": "pkg.product:make", "memory": 1_000_000_000}
    return Work(
        units=(
            Unit(a, size=4000, values={"pattern": "{day}"}, requests=2, repeats=1, **fetch),
            Unit(b, bound=5000, **fetch),
        ),
        tasks=(
            Task(f"rain-{a}", product=f"/store/rain-{a}", units=(a,), values={"how": setting}, **make),
            Task(
                f"rain-{b}",
                product=f"/store/rain-{b}",
                units=(a, b),
                held=(Held(f"/store/rain-{held}", f"/store/rain-{held}.provenance.json", "0" * 64),),
                cores=2,
                **make,
            ),
            Task(f"total-{b}", product=f"/store/total-{b}", needs=(f"rain-{b}",), **make),
        ),
        keep_raw=keep_raw,
    )


def text(**names) -> str:
    given = work(**names)
    return write_workflow(given, find_order(given, 10_000)).text


def table(written: str) -> dict[str, dict]:
    node = ast.parse(written.split("\nrule all:")[0]).body[0]
    return ast.literal_eval(node.value)


def test_the_stored_example():
    assert text() == EXAMPLE.read_text(encoding="utf-8")


def test_other_names_give_the_same_text_with_the_names_exchanged():
    other = text(source="gauge", a="alpha", b="beta", held="omega")
    for new, old in (("gauge", "radar"), ("alpha", "day1"), ("beta", "day2"), ("omega", "day0")):
        other = other.replace(new, old)
    assert other == text()


def test_a_held_day_is_named_with_its_digest_and_has_no_step():
    lines = table(text())
    assert not [name for name in lines if "day0" in name]
    reader = lines["make-rain-day2"]
    handed = json.loads(reader["work"])
    assert handed["held"] == [
        {"digest": "0" * 64, "product": "/store/rain-day0", "record": "/store/rain-day0.provenance.json"}
    ]
    assert handed["products"] == ["/store/rain-day0"]
    assert reader["after"] == ["endings/fetch-day1.json", "endings/fetch-day2.json"]
    assert lines["make-total-day2"]["after"] == ["endings/make-rain-day2.json"]


def test_a_deletion_comes_after_the_download_and_every_reader():
    lines = table(text())
    assert lines["delete-day1"]["after"] == [
        f"endings/{name}.json" for name in ("fetch-day1", "make-rain-day1", "make-rain-day2")
    ]
    assert not [name for name in table(text(keep_raw=True)) if name.startswith("delete")]
    assert "rule delete" not in text(keep_raw=True)


def test_a_download_waits_for_the_deletions_that_make_room():
    given = Work(
        units=tuple(Unit(n, "s", "p:f", "p:d", memory=1, size=10) for n in ("a", "b")),
        tasks=tuple(Task(n, "p:m", f"/{n}", memory=1, units=(n,)) for n in ("a", "b")),
        keep_raw=False,
    )
    lines = table(write_workflow(given, find_order(given, 10)).text)
    assert lines["fetch-b"]["waits"] == ["endings/delete-a.json"]


def test_one_changed_setting_changes_one_entry():
    before, after = table(text()), table(text(setting="sum"))
    assert [name for name in before if before[name] != after[name]] == ["make-rain-day1"]


def test_the_steps_are_the_lines_of_the_table():
    given = work()
    written = write_workflow(given, find_order(given, 10_000))
    assert [step.name for step in written.steps] == list(table(written.text))
    by_name = {step.name: step for step in written.steps}
    for name, line in table(written.text).items():
        assert [f"endings/{other}.json" for other in by_name[name].after] == line["after"] + line["waits"]
