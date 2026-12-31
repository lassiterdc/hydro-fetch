"""The three modes of running, from one workflow file, with stand-ins for SLURM."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.orchestration.machine import Mode
from tests.orchestration.fake_slurm import install
from tests.orchestration.stand_ins import Bench

SLURM = {"account": "lab", "partition": "standard"}
MAIN_PROCESS = {"time": "P3D", "memory": "1 GB"}
CLUSTER = {
    "image": "/images/x.sif",
    "step": {"time": "PT1H", "memory": "2 GB"},
    "modes": {
        "local": {"cores": 4, "memory": "4 GB"},
        "batch_job": {"simultaneous_jobs": 8, "main_process": MAIN_PROCESS},
        "1_job_many_srun_tasks": {"cores": 6, "memory": "9 GB", "time": "P3D", "main_process": {"memory": "1 GB"}},
    },
}
# The plugin waits long between its looks at a job, which a test does not need.
QUICK = "slurm-init-seconds-before-status-checks: 1\nseconds-between-status-checks: 1\n"


@pytest.fixture
def jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    commands, state = install(tmp_path)
    monkeypatch.setenv("PATH", f"{commands}{os.pathsep}{os.environ['PATH']}")
    return state


def profile(bench: Bench) -> Path:
    return bench.folder / "profile" / "config.yaml"


def quicker(bench: Bench) -> Bench:
    with open(profile(bench), "a", encoding="utf-8") as file:
        file.write(QUICK)
    return bench


def two_products_on_two_days(folder: Path, mode: Mode) -> Bench:
    bench = Bench(folder, {"u1": 100, "u2": 300}, **CLUSTER)
    tasks = []
    for day in "12":
        tasks.append(bench.task(f"rain-{day}", [f"u{day}"]))
        tasks.append(bench.task(f"fixed-{day}", needs=[f"rain-{day}"], add=5))
    return bench.prepare([bench.unit(name) for name in bench.sizes], tasks, mode=mode, slurm=SLURM)


def test_the_three_modes_give_equal_products(tmp_path, jobs):
    products, texts = {}, {}
    # The one mode that sends jobs comes last, so the others are seen to send none.
    modes: tuple[Mode, ...] = ("local", "1_job_many_srun_tasks", "batch_job")
    for mode in modes:
        folder = tmp_path / mode
        folder.mkdir()
        bench = two_products_on_two_days(folder, mode)
        if mode == "batch_job":
            quicker(bench)
        bench.run()
        assert bench.status == 0 and bench.engine == 0, bench.states()
        sent = [path.read_text(encoding="utf-8") for path in jobs.glob("*.sh")]
        if mode == "batch_job":
            # Two downloads and four products are jobs; the two deletions are not.
            assert len(sent) == 6
            assert sum("--target-jobs 'make:" in script for script in sent) == 4
        else:
            assert sent == []
        products[mode] = {path.name: path.read_bytes() for path in (folder / "products").iterdir()}
        # The tables differ only by the folder that each bench has of its own.
        texts[mode] = bench.flow.text.replace(str(folder), "")
    assert len(products["local"]) == 4
    assert products["local"] == products["1_job_many_srun_tasks"] == products["batch_job"]
    assert len(set(texts.values())) == 1


def most_at_once(bench: Bench, *kinds: str) -> int:
    spans = []
    for name, ending in bench.endings.items():
        if name.split("-")[0] in kinds:
            assert ending.started is not None and ending.ended is not None
            spans.append((ending.started, ending.ended))
    return max(sum(start <= moment < end for start, end in spans) for moment, _ in spans)


@pytest.mark.usefixtures("jobs")
def test_one_simultaneous_job_means_one_job_and_one_deletion_at_a_time(tmp_path):
    modes = CLUSTER["modes"] | {"batch_job": {"simultaneous_jobs": 1, "main_process": MAIN_PROCESS}}
    bench = Bench(tmp_path, {"u0": 100, "u1": 100}, **(CLUSTER | {"modes": modes}))
    bench.prepare(
        [bench.unit(name, sleep=0.5, delete_sleep=0.5) for name in bench.sizes],
        [bench.task(f"t{i}", [f"u{i}"], sleep=0.5) for i in range(2)],
        mode="batch_job",
        slurm=SLURM,
    )
    quicker(bench).run()
    assert bench.status == 0, bench.states()
    assert most_at_once(bench, "fetch", "make") == 1
    assert most_at_once(bench, "delete") == 1


@pytest.mark.usefixtures("jobs")
def test_a_machine_file_without_limits_holds_nothing_back(tmp_path):
    bench = Bench(tmp_path, {f"u{i}": 100 for i in range(3)}, None, **CLUSTER)
    del bench.settings["raw_limit"], bench.settings["requests_per_source"]
    bench.settings["modes"] = {"batch_job": {"main_process": {"time": "P7D", "memory": "4 GB"}}}
    bench.prepare(
        [bench.unit(name, sleep=1, requests=3) for name in bench.sizes],
        [bench.task(f"t{i}", [f"u{i}"]) for i in range(3)],
        mode="batch_job",
        slurm=SLURM,
    )
    text = profile(bench).read_text(encoding="utf-8")
    assert "jobs: unlimited" in text and "resources:" not in text.replace("default-resources:", "")
    quicker(bench).run()
    assert bench.status == 0 and bench.engine == 0 and bench.raw() == []
    assert not any(bench.order.waits.values()) and bench.order.peak == 300


@pytest.mark.parametrize(("memory", "asked", "limit"), [(1_000_000, 1, "1 MB"), (1_001_000, 2, "2 MB")])
def test_the_workflow_file_asks_for_the_megabytes_the_machine_file_is_checked_by(tmp_path, memory, asked, limit):
    bench = Bench(tmp_path, {"u0": 100}, modes={"local": {"cores": 4, "memory": limit}})
    units, tasks = [bench.unit("u0", memory=10**6)], [bench.task("t0", ["u0"], memory=memory)]
    bench.prepare(units, tasks)
    line = next(line for line in bench.flow.text.splitlines() if line.startswith("    'make-t0':"))
    assert f"'mem_mb': {asked}," in line
    bench.run()
    assert bench.status == 0 and bench.engine == 0
    if asked == 2:
        bench.settings["modes"] = {"local": {"cores": 4, "memory": "1 MB"}}
        with pytest.raises(ConfigurationError, match="tasks.t0.memory"):
            bench.prepare(units, tasks)
