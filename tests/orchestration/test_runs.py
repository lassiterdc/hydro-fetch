"""Whole runs in Snakemake with made-up files, and the raw bytes measured on disk."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from hydro_fetch.acquisition.claim import StoreClaimed, claim_store, give_back, state_ended
from hydro_fetch.acquisition.records import remove_run_files
from hydro_fetch.orchestration import machine, steps
from hydro_fetch.orchestration.work import Held
from hydro_fetch.product.record import lasting_digest
from tests.orchestration.stand_ins import RUN, Bench, most_requests

RECORD = (
    '{"@context":["https://w3id.org/ro/crate/1.2/context",{}],"@graph":[{"@id":"#action"},{"@id":"./","sha256":"abc"}]}'
)
SIZES = [3000, 7000, 2000, 6000, 4000, 1000, 8000, 5000]


def one_each(bench: Bench, *units: str, options: dict[str, dict[str, Any]] | None = None) -> Bench:
    """One download and one task for each unit, the task ``t{unit}``; ``options`` go to tasks by name."""
    names = list(units or bench.sizes)
    given = options or {}
    return bench.prepare(
        [bench.unit(name) for name in names],
        [bench.task(f"t{name}", [name], **given.get(f"t{name}", {})) for name in names],
    )


def cause(bench: Bench, step: str) -> str:
    text = bench.endings[step].cause
    assert text is not None
    return text


def eight(tmp_path: Path) -> Bench:
    bench = Bench(tmp_path, {f"u{i}": size for i, size in enumerate(SIZES)}, 12000)
    return one_each(bench, options={f"tu{i}": {"sleep": 0.2} for i in range(8)})


def test_eight_units_with_a_slow_reader_stay_within_the_limit(tmp_path):
    bench = eight(tmp_path).run()
    assert bench.engine == 0 and bench.status == 0 and bench.not_done() == []
    assert 8000 <= bench.peak <= 12000
    assert bench.raw() == [] and bench.records() == 8


def test_two_days_with_space_for_one_unit_never_hold_both(tmp_path):
    bench = Bench(tmp_path, {"u0": 5000, "u1": 5000}, 5000)
    one_each(bench, options={"tu0": {"sleep": 0.3}, "tu1": {"sleep": 0.3}}).run()
    assert bench.status == 0 and bench.peak == 5000 and bench.raw() == []


def test_day_three_of_six_fails_with_space_for_one_unit(tmp_path):
    bench = Bench(tmp_path, {f"u{i}": 5000 for i in range(6)}, 5000)
    one_each(bench, options={"tu2": {"fail": "processing"}}).run()
    assert bench.status == 3 and bench.not_done() == ["make-tu2"]
    assert bench.peak <= 5000 and bench.raw() == [] and bench.records() == 6


def test_the_second_dataset_of_a_day_fails(tmp_path):
    bench = Bench(tmp_path, {**{f"a{i}": 5000 for i in range(4)}, **{f"b{i}": 10 for i in range(4)}}, 5010)
    bench.prepare(
        [bench.unit(name, missing=name == "b2") for name in bench.sizes],
        [bench.task(f"t{i}", [f"a{i}", f"b{i}"]) for i in range(4)] + [bench.task("later", needs=["t2"])],
    ).run()
    assert bench.status == 2 and bench.raw() == [] and bench.records() == 7
    assert bench.not_done() == ["fetch-b2", "make-later", "make-t2"]
    assert bench.states()["make-t2"] == bench.states()["make-later"] == "not_possible"
    assert bench.endings["make-later"].because_of == "fetch-b2"
    assert not [entry for entry in bench.log("open") if entry["step"] == "make-t2"]


def test_a_failed_day_leaves_the_others_and_its_later_step_opens_nothing(tmp_path):
    bench = Bench(tmp_path, {"u1": 100, "u2": 100, "u3": 100}, 100)
    bench.prepare(
        [bench.unit(name) for name in bench.sizes],
        [
            bench.task("d1", ["u1"]),
            bench.task("d2", ["u2"], fail="processing"),
            bench.task("later2", ["u2"], needs=["d2"]),
            bench.task("d3", ["u3"]),
        ],
    ).run()
    assert bench.status == 3 and bench.not_done() == ["make-d2", "make-later2"]
    assert bench.states()["make-later2"] == "not_possible" and bench.endings["make-later2"].because_of == "make-d2"
    assert not [entry for entry in bench.log("open", "make") if entry["step"] == "make-later2"]
    assert sorted(bench.totals()) == ["d1", "d3"] and bench.raw() == []


@pytest.mark.parametrize(
    ("missing", "failures", "status"),
    [
        (False, {}, 0),
        (True, {"tu1": {"fail": "processing"}}, 2),
        (False, {"tu0": {"fail": "configuration"}, "tu1": {"fail": "processing"}}, 1),
    ],
    ids=["no failure", "download and calculation", "configuration"],
)
def test_the_status_of_a_run(tmp_path, missing, failures, status):
    bench = Bench(tmp_path, {"u0": 100, "u1": 100, "u2": 100})
    bench.prepare(
        [bench.unit(name, missing=missing and name == "u2") for name in bench.sizes],
        [bench.task(f"t{name}", [name], **failures.get(f"t{name}", {})) for name in bench.sizes],
    ).run()
    assert bench.status == status and bench.engine == 0


def test_a_killed_step_fails_and_keeps_its_raw_file_until_the_end_of_the_run_is_stated(tmp_path):
    bench = Bench(tmp_path, {f"u{i}": 5000 for i in range(3)}, 5000)
    bench.prepare(
        [bench.unit(name) for name in bench.sizes],
        [bench.task("t0", ["u0"]), bench.task("t1", ["u1"], kill=True), bench.task("t2", ["u2"]), bench.task("x")],
    ).run()
    assert bench.status == 3 and bench.engine != 0
    assert bench.endings["make-t1"].status == 3 and not (bench.folder / steps.ENDINGS / "make-t1.json").exists()
    assert bench.states() == {
        "fetch-u0": "done",
        "fetch-u1": "done",
        "fetch-u2": "not_started",
        "make-t0": "done",
        "make-t1": "failed",
        "make-t2": "not_started",
        "make-x": "done",
        "delete-u0": "done",
        "delete-u1": "not_started",
        "delete-u2": "not_started",
    }
    assert len(bench.raw()) == 1 and bench.records() == 2
    with pytest.raises(StoreClaimed):
        claim_store(bench.store, RUN)
    state_ended(bench.store, bench.claim.number, "a person")
    remove_run_files(claim_store(bench.store, RUN))
    assert bench.raw() == [] and bench.records() == 2


def test_a_failed_deletion_stops_the_download_that_waits_for_it(tmp_path):
    bench = Bench(tmp_path, {"u0": 5000, "u1": 5000}, 5000)
    bench.prepare(
        [bench.unit("u0", fail_delete=True), bench.unit("u1")], [bench.task("t0", ["u0"]), bench.task("t1", ["u1"])]
    ).run()
    assert bench.status == 3 and bench.states()["delete-u0"] == "failed"
    assert bench.states()["fetch-u1"] == bench.states()["make-t1"] == "not_started"
    assert bench.peak <= 5000 and len(bench.raw()) == 1


def test_raw_files_stay_while_a_reader_has_a_repeat_left(tmp_path):
    bench = Bench(tmp_path, {"u0": 100})
    # ``x`` has no repeat of its own, although the rule of its kind has two.
    bench.prepare(
        [bench.unit("u0")], [bench.task("t0", ["u0"], repeats=2, fail="processing"), bench.task("x", kill=True)]
    ).run()
    made = [entry["step"] for entry in bench.log("make")]
    assert made.count("make-t0") == 3 and made.count("make-x") == 1
    assert len(bench.log("open")) == 3
    assert bench.states()["make-x"] == "failed" and bench.status == 3
    tries = [entry["at"] for entry in bench.log("make") if entry["step"] == "make-t0"]
    assert bench.log("delete")[0]["at"] > max(tries) and bench.raw() == []


@pytest.mark.parametrize("changed", [True, False], ids=["changed source", "damaged file"])
def test_only_a_changed_source_ends_the_run(tmp_path, changed):
    bench = Bench(tmp_path, {f"u{i}": 100 for i in range(6)}, modes={"local": {"cores": 2, "memory": "4 GB"}})
    if changed:
        one_each(bench, "u1").run()
        assert bench.status == 0
        give_back(bench.claim)
        bench.claim = claim_store(bench.store, RUN)
        (bench.source / "u1" / "a").write_bytes(b"other")
        bench.sizes["u1"] = 5
    bench.prepare(
        [bench.unit(name, sleep=0.3) for name in bench.sizes],
        [
            bench.task(f"t{i}", [f"u{i}"], **({"fail": "processing"} if i == 1 and not changed else {}))
            for i in range(6)
        ],
    ).run()
    halt = bench.folder / steps.HALT
    if changed:
        assert bench.status == 2 and "not_started" in bench.states().values()
        assert "changes" in cause(bench, "fetch-u1")
        assert "changes" in json.loads(halt.read_text(encoding="utf-8"))["cause"]
        # A function called just after the look for the halt counts as running already.
        assert all(entry["at"] <= halt.stat().st_mtime + 0.5 for entry in bench.log("make", "fetch", "delete"))
    else:
        assert bench.status == 3 and bench.not_done() == ["make-t1"] and not halt.exists()


def test_a_download_larger_than_its_size_stops_before_that_byte(tmp_path):
    bench = Bench(tmp_path, {"u0": 5000, "u1": 100})
    bench.prepare(
        [bench.unit("u0", size=4000), bench.unit("u1")], [bench.task("t0", ["u0"]), bench.task("t1", ["u1"])]
    ).run()
    assert bench.status == 2 and "TooLarge" in cause(bench, "fetch-u0")
    assert bench.peak <= 4100 and bench.raw() == [] and bench.states()["make-t1"] == "done"


@pytest.mark.parametrize("where", ["incoming", "moved"])
@pytest.mark.parametrize("clear", [True, False], ids=["cleared", "not cleared"])
def test_a_download_killed_and_repeated_counts_what_the_first_try_left(tmp_path, where, clear):
    bench = Bench(tmp_path, {"pair": 10000}, 10000)
    bench.prepare([bench.unit("pair", repeats=1, kill_once=where, clear=clear)], [bench.task("t", ["pair"])]).run()
    assert len(bench.log("killed")) == 1 and bench.peak >= 8000
    if clear:
        assert bench.status == 0 and bench.peak <= 10000 and bench.raw() == []
        return
    # The control: without the clearing the same case fails.
    assert bench.status == 2 and "TooLarge" in cause(bench, "fetch-pair")
    if where == "incoming":
        assert bench.peak <= 10000
    else:
        assert bench.peak > 10000  # a file that had been moved is not seen by the next try


def test_a_download_killed_after_its_record_fetches_nothing_again(tmp_path):
    bench = Bench(tmp_path, {"u0": 100})
    bench.prepare([bench.unit("u0", repeats=1, kill_once="published")], [bench.task("t0", ["u0"])]).run()
    assert bench.status == 0 and len(bench.log("fetch")) == 2 and len(bench.log("transfer")) == 1
    assert bench.records() == 1 and bench.raw() == []


def test_a_run_that_keeps_raw_files_deletes_none_and_has_no_limit(tmp_path):
    bench = Bench(tmp_path, {"u0": 5000, "u1": 100}, 1)
    bench.prepare(
        [bench.unit(name, keep=True) for name in bench.sizes],
        [bench.task("t0", ["u0"]), bench.task("t1", ["u1"])],
        keep=True,
    ).run()
    assert bench.status == 0 and len(bench.raw()) == 2 and bench.records() == 2 and not bench.log("delete")


def held_day(folder: Path, name: str, total: int) -> Held:
    product, record = folder / f"{name}.json", folder / f"{name}.record"
    product.write_text(json.dumps({"total": total}), encoding="utf-8")
    record.write_text(RECORD, encoding="utf-8")
    return Held(str(product), str(record), lasting_digest(record))


@pytest.mark.parametrize("fault", [None, "gone", "record changed", "end written"])
def test_a_held_product_is_checked_by_the_step_that_reads_it(tmp_path, fault):
    bench = Bench(tmp_path, {"u5": 100})
    held = held_day(tmp_path, "d4", 7)
    record = Path(held.record)
    if fault == "gone":
        Path(held.product).unlink()
    elif fault == "record changed":
        record.write_text(RECORD.replace("abc", "abd"), encoding="utf-8")
    elif fault == "end written":
        record.write_text(RECORD.replace('"#action"', '"#action","endTime":"2026-01-01"'), encoding="utf-8")
    bench.prepare([bench.unit("u5")], [bench.task("d5", ["u5"], held=[held]), bench.task("other")]).run()
    assert bench.states()["make-other"] == "done"
    if fault in ("gone", "record changed"):
        assert bench.status == 3 and bench.not_done() == ["make-d5"] and held.product in cause(bench, "make-d5")
    else:
        assert bench.status == 0 and bench.totals()["d5"] == 107


def test_one_new_day_beside_four_held_ones_and_one_raw_file_gone(tmp_path):
    bench = Bench(tmp_path, {"pair": 1000})
    bench.prepare([bench.unit("pair", keep=True)], [bench.task("first", ["pair"])], keep=True).run()
    assert bench.status == 0
    give_back(bench.claim)
    bench.claim = claim_store(bench.store, RUN)
    gone = next((bench.store / "files").rglob("*-pair-b"))
    gone.unlink()
    (tmp_path / "held").mkdir()
    held = [held_day(tmp_path / "held", f"d{day}", day) for day in range(1, 5)]
    before = {item.product: Path(item.product).stat().st_mtime_ns for item in held}
    bench.prepare([bench.unit("pair", keep=True)], [bench.task("d5", ["pair"], held=held)], keep=True)
    assert [step.name for step in bench.flow.steps] == ["fetch-pair", "make-d5"]
    bench.run()
    assert bench.status == 0 and gone.exists() and bench.totals()["d5"] == 1000 + 10
    assert {item.product: Path(item.product).stat().st_mtime_ns for item in held} == before


@pytest.mark.parametrize("where", ["SNAKEMAKE_PROFILE", "profiles/default"])
def test_a_settings_file_of_snakemake_elsewhere_changes_nothing(tmp_path, monkeypatch, where):
    bench = one_each(Bench(tmp_path, {"u0": 100}))
    foreign = tmp_path / "foreign" if where == "SNAKEMAKE_PROFILE" else bench.folder / "profiles" / "default"
    foreign.mkdir(parents=True)
    (foreign / "config.yaml").write_text("no-such-setting: 1\n", encoding="utf-8")
    if where == "SNAKEMAKE_PROFILE":
        monkeypatch.setenv("SNAKEMAKE_PROFILE", str(foreign))
    bench.run()
    assert bench.status == 0 and bench.engine == 0 and bench.not_done() == []


def test_the_limit_on_requests_holds_over_all_steps(tmp_path):
    bench = Bench(
        tmp_path,
        {f"u{i}": 100 for i in range(6)},
        modes={"local": {"cores": 6, "memory": "4 GB"}},
        requests_per_source={"default": 9, "src": 3},
    )
    bench.prepare(
        [bench.unit(name, requests=1 + i % 2, until_requests=3, sleep=0.3) for i, name in enumerate(bench.sizes)],
        [bench.task(f"t{i}", [f"u{i}"]) for i in range(6)],
    ).run()
    assert bench.status == 0 and most_requests(bench.log_file) == 3


def neighbours(tmp_path: Path) -> Bench:
    bench = Bench(tmp_path, {f"u{i}": 100 * (i + 1) for i in range(4)}, 900)
    near = [[j for j in (i - 1, i, i + 1) if 0 <= j < 4] for i in range(4)]
    return bench.prepare(
        [bench.unit(name) for name in bench.sizes],
        [bench.task(f"t{i}", [f"u{j}" for j in near[i]]) for i in range(4)]
        + [bench.task(f"s{i}", needs=[f"t{j}" for j in near[i]]) for i in range(4)],
    )


def test_snakemake_lists_the_file_without_running_it(tmp_path):
    bench = neighbours(tmp_path)
    environment = machine.engine_environment(os.environ | bench.environment())
    listed = subprocess.run(
        [*machine.engine_command(bench.folder), "--dry-run", "--quiet", "rules"],
        env=environment,
        capture_output=True,
        text=True,
    )
    assert listed.returncode == 0, listed.stderr
    counts = {line.split()[0]: line.split()[1] for line in listed.stdout.splitlines() if len(line.split()) == 2}
    assert counts["fetch"] == counts["delete"] == "4" and counts["make"] == "8"
    assert not bench.log_file.exists() and list((bench.folder / steps.ENDINGS).iterdir()) == []


def test_a_day_reads_its_neighbours(tmp_path):
    bench = neighbours(tmp_path).run()
    assert bench.status == 0 and bench.raw() == [] and bench.peak <= 900
    totals = bench.totals()
    assert (totals["t0"], totals["t1"], totals["t3"], totals["s0"]) == (300, 600, 700, 900)


def test_one_core_and_four_give_equal_products(tmp_path):
    products = []
    for cores in (1, 4):
        bench = Bench(
            tmp_path / str(cores), {"u0": 100, "u1": 200}, modes={"local": {"cores": cores, "memory": "4 GB"}}
        )
        bench.prepare(
            [bench.unit(name) for name in bench.sizes],
            [bench.task("t0", ["u0"]), bench.task("t1", ["u1"]), bench.task("sum", needs=["t0", "t1"])],
        ).run()
        assert bench.status == 0
        products.append({path.name: path.read_bytes() for path in (bench.tmp / "products").iterdir()})
    assert products[0] == products[1] and len(products[0]) == 3


def stated_and_received(bench: Bench) -> tuple[dict[str, dict], dict[str, dict]]:
    """What the workflow file states for each step, and what each function got."""
    table = ast.literal_eval(bench.flow.text.split("STEPS = ", 1)[1].split("\n\nrule all:", 1)[0])
    stated = {}
    for name, line in table.items():
        work = json.loads(line["work"])
        del work["call"]
        work.pop("held", None)
        work |= {key: tuple(work[key]) for key in ("products", "units") if key in work}
        stated[name] = json.loads(json.dumps(asdict(steps.Call(**work))))
    return stated, {entry["step"]: entry["call"] for entry in bench.log("fetch", "make", "delete")}


@pytest.mark.parametrize("added", [False, True], ids=["as written", "a value added on the way"])
def test_every_function_gets_what_stands_in_the_workflow_file(tmp_path, added):
    bench = Bench(tmp_path, {"u0": 100})
    held = held_day(tmp_path, "before", 1)
    bench.prepare([bench.unit("u0")], [bench.task("t0", ["u0"], held=[held], add=3, setting="{brace} 'quote' \u00e9")])
    if added:
        written = bench.folder / "Snakefile"
        text = written.read_text(encoding="utf-8")
        assert '"add":3' in text
        written.write_text(text.replace('"add":3', '"add":3,"extra":1'), encoding="utf-8")
    bench.run()
    assert bench.status == 0
    stated, received = stated_and_received(bench)
    assert sorted(received) == sorted(stated) == ["delete-u0", "fetch-u0", "make-t0"]
    assert (received != stated) is added
