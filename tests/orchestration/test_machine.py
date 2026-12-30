"""The machine file read, the profile written, and how Snakemake is started with it."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.orchestration import machine
from hydro_fetch.orchestration.work import Task, Unit, Work

SLURM = {"account": "quinnlab", "partition": "standard"}
LOCAL = {"cores": 8, "memory": "16 GB"}
DESKTOP = {"raw_limit": "10 GB", "requests_per_source": {"default": 4}, "modes": {"local": LOCAL}}
CLUSTER = {
    "image": "/scratch/hydro-fetch/images/hydro-fetch.sif",
    "step": {"time": "PT8H", "memory": "768 GB"},
    "modes": {
        "batch_job": {"simultaneous_jobs": 20, "main_process": {"time": "P3D", "memory": "4 GB"}},
        "1_job_many_srun_tasks": {
            "cores": 96,
            "memory": "768 GB",
            "time": "P7D",
            "main_process": {"memory": "4 GB"},
        },
    },
}


def machine_file(tmp_path: Path, settings: Any, slurm: dict[str, Any] | None = None, **other: Any) -> Path:
    path = tmp_path / "machine.yaml"
    content: dict[str, Any] = {
        "description": "a machine",
        "outputs_root": "/out",
        "stores": {},
        **other,
        "run": settings,
    }
    if slurm is not None:
        content["slurm"] = slurm
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def unit(name: str = "u1", **fields: Any) -> Unit:
    given: dict[str, Any] = {
        "source": "src",
        "fetch": "pkg.mod:fetch",
        "delete": "pkg.mod:delete",
        "memory": 1_000_000,
        "size": 10,
    }
    given.update(fields)
    return Unit(name=name, **given)


def task(name: str = "t1", **fields: Any) -> Task:
    given: dict[str, Any] = {"make": "pkg.mod:make", "product": f"/p/{name}", "memory": 1_000_000}
    given.update(fields)
    return Task(name=name, **given)


def work(*units: Unit, tasks: tuple[Task, ...] = ()) -> Work:
    return Work(tuple(units), tasks, False)


def refused(call: Callable[[], Any]) -> list[Problem]:
    with pytest.raises(ConfigurationError) as raised:
        call()
    return list(raised.value.problems)


def profile_of(
    tmp_path: Path, settings: Any, mode: machine.Mode, given: Work, slurm: Any = None, **kwargs: Any
) -> dict:
    path = machine_file(tmp_path, settings, slurm)
    sources = list(kwargs.pop("sources", ["src"]))
    return yaml.safe_load(machine.write_profile(machine.read_settings(path, mode, sources), mode, given))


def test_reads_run_and_slurm_and_does_not_look_at_other_parts(tmp_path: Path) -> None:
    path = machine_file(tmp_path, DESKTOP, SLURM, future_part={"anything": 1})
    settings = machine.read_settings(path, "local", ["src"])
    assert settings.run.modes.local is not None
    assert settings.run.modes.local.cores == 8
    assert settings.run.modes.local.memory == 16_000
    assert settings.raw_bytes == 10_000_000_000
    assert settings.slurm is not None and settings.slurm.account == "quinnlab"
    assert settings.slurm.partition == "standard"

    cluster = machine_file(tmp_path, CLUSTER, SLURM)
    for mode in ("batch_job", "1_job_many_srun_tasks"):
        settings = machine.read_settings(cluster, mode, ["src"])
        assert settings.run.step is not None
        assert settings.run.step.time == 480
        assert settings.run.step.memory == 768_000
        assert settings.run.modes.large_job is not None and settings.run.modes.large_job.cores == 96


def test_sizes_and_times_carry_their_unit(tmp_path: Path) -> None:
    for stated, expected in (("500 MB", 500_000_000), ("10 GB", 10_000_000_000), ("2 TB", 2_000_000_000_000)):
        path = machine_file(tmp_path, {"raw_limit": stated, "modes": {"local": LOCAL}})
        assert machine.read_settings(path, "local", ["src"]).raw_bytes == expected
    for stated, expected in (("PT30M", 30), ("PT8H", 480), ("P3D", 4320)):
        settings = {**CLUSTER, "step": {"time": stated, "memory": "768 GB"}}
        path = machine_file(tmp_path, settings, SLURM)
        chosen = machine.read_settings(path, "batch_job", ["src"])
        assert chosen.run.step is not None
        assert chosen.run.step.time == expected
    for stated, expected in (("32 MB", 32), ("16 GB", 16_000), ("1 TB", 1_000_000)):
        path = machine_file(tmp_path, {"modes": {"local": {"cores": 1, "memory": stated}}})
        settings = machine.read_settings(path, "local", ["src"])
        assert settings.run.modes.local is not None and settings.run.modes.local.memory == expected


@pytest.mark.parametrize(
    ("settings", "mode", "fragment"),
    [
        ({**DESKTOP, "secret": 1}, "local", "run.secret"),
        ({"modes": {"local": {**LOCAL, "threads": 2}}}, "local", "run.modes.local.threads"),
        ({"modes": {**DESKTOP["modes"], "other": {}}}, "local", "run.modes.other"),
        ({**DESKTOP, "raw_limit": "10GB"}, "local", "run.raw_limit"),
        ({**DESKTOP, "raw_limit": "10 GiB"}, "local", "run.raw_limit"),
        ({**DESKTOP, "raw_limit": "10 gb"}, "local", "run.raw_limit"),
        ({**DESKTOP, "raw_limit": "10 GB\n"}, "local", "run.raw_limit"),
        ({**DESKTOP, "raw_limit": 10}, "local", "run.raw_limit"),
        ({**DESKTOP, "raw_limit": "0 GB"}, "local", "run.raw_limit"),
        ({**DESKTOP, "raw_limit": "1.5 GB"}, "local", "run.raw_limit"),
        ({"modes": {"local": {"cores": 0, "memory": "16 GB"}}}, "local", "run.modes.local.cores"),
        ({"modes": {"local": {"cores": 1.5, "memory": "16 GB"}}}, "local", "run.modes.local.cores"),
        ({"modes": {"local": {"cores": "8", "memory": "16 GB"}}}, "local", "run.modes.local.cores"),
        (
            {
                **CLUSTER,
                "modes": {**CLUSTER["modes"], "batch_job": {**CLUSTER["modes"]["batch_job"], "simultaneous_jobs": 0}},
            },
            "batch_job",
            "run.modes.batch_job.simultaneous_jobs",
        ),
        ({**CLUSTER, "step": {"time": "8:00:00", "memory": "768 GB"}}, "batch_job", "run.step.time"),
        ({**CLUSTER, "step": {"time": "P0D", "memory": "768 GB"}}, "batch_job", "run.step.time"),
        ({**CLUSTER, "step": {"time": "P2W", "memory": "768 GB"}}, "batch_job", "run.step.time"),
        ({**CLUSTER, "step": {"time": "PT8H30M", "memory": "768 GB"}}, "batch_job", "run.step.time"),
        ({**CLUSTER, "step": {"time": 480, "memory": "768 GB"}}, "batch_job", "run.step.time"),
        ({**CLUSTER, "image": "images/hydro-fetch.sif"}, "batch_job", "run.image"),
        ({**CLUSTER, "image": "/images/../hydro-fetch.sif"}, "batch_job", "run.image"),
        ({**CLUSTER, "image": "/images/hydro-fetch/"}, "batch_job", "run.image"),
        ({**CLUSTER, "image": "/images/./hydro-fetch.sif"}, "batch_job", "run.image"),
    ],
)
def test_an_unknown_word_or_a_wrong_form_is_refused_with_its_place(
    tmp_path: Path, settings: Any, mode: machine.Mode, fragment: str
) -> None:
    path = machine_file(tmp_path, settings, SLURM)
    problems = refused(lambda: machine.read_settings(path, mode, ["src"]))
    places = [problem.where for problem in problems]
    assert f"{path}: {fragment}" in places


def test_a_file_without_run_or_without_modes_is_refused_with_its_place(tmp_path: Path) -> None:
    path = tmp_path / "machine.yaml"
    path.write_text(yaml.safe_dump({"description": "a machine", "outputs_root": "/out", "stores": {}}))
    assert [problem.where for problem in refused(lambda: machine.read_settings(path, "local", []))] == [f"{path}: run"]
    path = machine_file(tmp_path, {})
    assert refused(lambda: machine.read_settings(path, "local", []))
    path = machine_file(tmp_path, {"modes": {}})
    problems = refused(lambda: machine.read_settings(path, "local", []))
    assert any(problem.where == f"{path}: run.modes" and "at least one mode" in problem.message for problem in problems)


def test_a_mode_the_machine_lacks_is_refused_by_name(tmp_path: Path) -> None:
    desktop = machine_file(tmp_path, DESKTOP, SLURM)
    problems = refused(lambda: machine.read_settings(desktop, "batch_job", ["src"]))
    assert [problem.where for problem in problems] == ["mode"]
    assert "local" in problems[0].message and problems[0].value == "batch_job"
    cluster = machine_file(tmp_path, CLUSTER, SLURM)
    problems = refused(lambda: machine.read_settings(cluster, "local", ["src"]))
    assert [problem.where for problem in problems] == ["mode"]
    assert "batch_job" in problems[0].message and "1_job_many_srun_tasks" in problems[0].message


def test_a_request_limit_for_an_unknown_source_is_refused_with_its_place(tmp_path: Path) -> None:
    settings = {**DESKTOP, "requests_per_source": {"default": 4, "mrms": 2}}
    path = machine_file(tmp_path, settings)
    problems = refused(lambda: machine.read_settings(path, "local", ["src"]))
    assert [problem.where for problem in problems] == [f"{path}: run.requests_per_source.mrms"]
    assert problems[0].value == "mrms"
    accepted = machine.read_settings(path, "local", ["src", "mrms"])
    assert accepted.run.requests_per_source == {"default": 4, "mrms": 2}


def test_requests_per_source_without_a_default_is_refused_with_its_place(tmp_path: Path) -> None:
    path = machine_file(tmp_path, {**DESKTOP, "requests_per_source": {"src": 2}})
    problems = refused(lambda: machine.read_settings(path, "local", ["src"]))
    assert [problem.where for problem in problems] == [f"{path}: run.requests_per_source.default"]


def test_a_cluster_mode_needs_slurm_image_and_step(tmp_path: Path) -> None:
    bare = {name: value for name, value in CLUSTER.items() if name not in ("image", "step")}
    path = machine_file(tmp_path, bare)
    problems = refused(lambda: machine.read_settings(path, "batch_job", ["src"]))
    assert [problem.where for problem in problems] == [f"{path}: run.image", f"{path}: run.step", f"{path}: slurm"]


def test_every_problem_stands_in_one_refusal(tmp_path: Path) -> None:
    settings = {"modes": {"local": LOCAL}, "requests_per_source": {"default": 4, "mrms": 2}}
    path = machine_file(tmp_path, settings)
    problems = refused(lambda: machine.read_settings(path, "batch_job", ["src"]))
    assert {problem.where for problem in problems} == {"mode", f"{path}: run.requests_per_source.mrms"}
    assert len(problems) == 2


@pytest.mark.parametrize(
    ("settings", "mode", "fragment"),
    [
        ({**DESKTOP, "raw_limit": None}, "local", "run.raw_limit"),
        ({**DESKTOP, "requests_per_source": None}, "local", "run.requests_per_source"),
        (
            {
                **CLUSTER,
                "modes": {
                    **CLUSTER["modes"],
                    "batch_job": {**CLUSTER["modes"]["batch_job"], "simultaneous_jobs": None},
                },
            },
            "batch_job",
            "run.modes.batch_job.simultaneous_jobs",
        ),
    ],
)
def test_a_limit_written_without_a_value_is_refused_with_its_place(
    tmp_path: Path, settings: Any, mode: machine.Mode, fragment: str
) -> None:
    path = machine_file(tmp_path, settings, SLURM)
    problems = refused(lambda: machine.read_settings(path, mode, ["src"]))
    assert f"{path}: {fragment}" in [problem.where for problem in problems]


def test_the_local_profile_holds_cores_memory_and_requests(tmp_path: Path) -> None:
    settings = {**DESKTOP, "requests_per_source": {"default": 4, "src": 2}}
    given = work(unit("u1", requests=2), unit("u2", source="other", requests=1), tasks=(task("t1"),))
    profile = profile_of(tmp_path, settings, "local", given, sources=["src", "other"])
    assert profile["cores"] == 8
    assert profile["resources"] == ["requests_other=4", "requests_src=2", "mem_mb=16000"]
    assert profile["rerun-triggers"] == ["mtime"]
    assert "executor" not in profile
    assert "jobs" not in profile


def test_the_large_job_leaves_out_one_core_and_the_memory_of_the_main_process(tmp_path: Path) -> None:
    settings = {
        **CLUSTER,
        "modes": {
            "1_job_many_srun_tasks": {
                "cores": 6,
                "memory": "9 GB",
                "time": "P7D",
                "main_process": {"memory": "1 GB"},
            }
        },
    }
    given = work(unit(), tasks=(task(),))
    profile = profile_of(tmp_path, settings, "1_job_many_srun_tasks", given, SLURM)
    assert profile["cores"] == 5
    assert profile["resources"] == ["mem_mb=8000"]
    assert profile["rerun-triggers"] == ["mtime"]
    assert "executor" not in profile and "jobs" not in profile


def test_the_step_memory_caps_a_step_in_a_cluster_mode(tmp_path: Path) -> None:
    settings = {
        **CLUSTER,
        "step": {"time": "PT8H", "memory": "2 MB"},
        "modes": {
            "1_job_many_srun_tasks": {
                "cores": 6,
                "memory": "9 GB",
                "time": "P7D",
                "main_process": {"memory": "1 GB"},
            }
        },
    }
    path = machine_file(tmp_path, settings, SLURM)
    chosen = machine.read_settings(path, "1_job_many_srun_tasks", ["src"])
    accepted = machine.write_profile(chosen, "1_job_many_srun_tasks", work(unit(memory=2_000_000)))
    # The steps share the whole job less the main process, and the step memory caps one step alone.
    assert yaml.safe_load(accepted)["resources"] == ["mem_mb=8000"]
    problems = refused(lambda: machine.write_profile(chosen, "1_job_many_srun_tasks", work(unit(memory=2_001_000))))
    assert [problem.where for problem in problems] == ["units.u1.memory"]


def test_the_batch_job_profile_sends_one_job_for_each_step(tmp_path: Path) -> None:
    settings = {**CLUSTER, "step": {"time": "PT1H", "memory": "2 GB"}}
    given = work(unit(), tasks=(task(),))
    profile = profile_of(tmp_path, settings, "batch_job", given, SLURM)
    assert profile["executor"] == "slurm"
    assert profile["jobs"] == 20
    assert profile["local-cores"] == 1
    assert profile["default-resources"] == [
        "slurm_account='quinnlab'",
        "slurm_partition='standard'",
        "runtime=60",
    ]
    assert "cores" not in profile
    assert "resources" not in profile
    assert profile["rerun-triggers"] == ["mtime"]


def test_a_limit_left_out_does_not_stand_in_the_profile(tmp_path: Path) -> None:
    desktop = {"modes": {"local": LOCAL}}
    given = work(unit(), tasks=(task(),))
    profile = profile_of(tmp_path, desktop, "local", given)
    assert profile["resources"] == ["mem_mb=16000"]
    path = machine_file(tmp_path, desktop)
    assert machine.read_settings(path, "local", ["src"]).raw_bytes is None

    cluster = {
        "image": CLUSTER["image"],
        "step": {"time": "P7D", "memory": "768 GB"},
        "modes": {
            "batch_job": {"main_process": {"time": "P7D", "memory": "4 GB"}},
            "1_job_many_srun_tasks": {
                "cores": 96,
                "memory": "768 GB",
                "time": "P7D",
                "main_process": {"memory": "4 GB"},
            },
        },
    }
    batch = profile_of(tmp_path, cluster, "batch_job", given, SLURM)
    assert batch["jobs"] == "unlimited"
    assert "resources" not in batch
    large = profile_of(tmp_path, cluster, "1_job_many_srun_tasks", given, SLURM)
    assert large["resources"] == ["mem_mb=764000"]
    assert not [name for name in large if name == "requests_per_source" or name == "raw_limit"]


def test_requests_are_counted_over_all_steps_in_every_mode(tmp_path: Path) -> None:
    machine_settings = {
        **CLUSTER,
        "requests_per_source": {"default": 4, "src": 2},
        "modes": {**CLUSTER["modes"], "local": LOCAL},
    }
    given = work(unit("u1", requests=2), unit("u2", source="other", requests=1), tasks=(task(),))
    for mode in ("local", "batch_job", "1_job_many_srun_tasks"):
        profile = profile_of(tmp_path, machine_settings, mode, given, SLURM, sources=["src", "other"])
        assert "requests_other=4" in profile["resources"]
        assert "requests_src=2" in profile["resources"]


def test_work_the_machine_cannot_do_is_refused_with_its_place(tmp_path: Path) -> None:
    path = machine_file(
        tmp_path, {"modes": {"local": {"cores": 2, "memory": "1 MB"}}, "requests_per_source": {"default": 2}}
    )
    chosen = machine.read_settings(path, "local", ["src"])
    machine.write_profile(chosen, "local", work(unit(memory=1_000_000), tasks=(task(memory=1_000_000),)))

    problems = refused(lambda: machine.write_profile(chosen, "local", work(unit(memory=1_001_000))))
    assert [problem.where for problem in problems] == ["units.u1.memory"]
    assert "1 MB" in problems[0].message
    problems = refused(lambda: machine.write_profile(chosen, "local", work(tasks=(task(memory=1_001_000),))))
    assert [problem.where for problem in problems] == ["tasks.t1.memory"]

    bad = unit(cores=3, memory=1_001_000, requests=3)
    bad_task = task(cores=3, memory=1_001_000)
    problems = refused(lambda: machine.write_profile(chosen, "local", work(bad, tasks=(bad_task,))))
    assert [problem.where for problem in problems] == [
        "units.u1.cores",
        "units.u1.memory",
        "tasks.t1.cores",
        "tasks.t1.memory",
        "units.u1.requests",
    ]


def test_a_request_limit_for_a_source_is_used_for_its_units(tmp_path: Path) -> None:
    path = machine_file(tmp_path, {**DESKTOP, "requests_per_source": {"default": 4, "src": 2}})
    chosen = machine.read_settings(path, "local", ["src", "other"])
    problems = refused(lambda: machine.write_profile(chosen, "local", work(unit("u1", source="src", requests=3))))
    assert [problem.where for problem in problems] == ["units.u1.requests"]
    assert "2" in problems[0].message
    machine.write_profile(chosen, "local", work(unit("u1", source="other", requests=3)))


def test_the_three_modes_differ_only_in_the_profile(tmp_path: Path) -> None:
    settings = {**CLUSTER, "modes": {**CLUSTER["modes"], "local": LOCAL}}
    path = machine_file(tmp_path, settings, SLURM)
    chosen = machine.read_settings(path, "local", ["src"])
    given = work(unit(), tasks=(task(),))
    profiles = {
        mode: yaml.safe_load(machine.write_profile(chosen, mode, given))
        for mode in ("local", "batch_job", "1_job_many_srun_tasks")
    }
    assert len({yaml.safe_dump(profile) for profile in profiles.values()}) == 3
    assert "executor" in profiles["batch_job"]
    assert "executor" not in profiles["local"] and "executor" not in profiles["1_job_many_srun_tasks"]
    for profile in profiles.values():
        assert profile["rerun-triggers"] == ["mtime"]
    folder = tmp_path / "start"
    commands = [machine.engine_command(folder) for _ in profiles]
    assert all(command == commands[0] for command in commands)
    assert commands[0][commands[0].index("--snakefile") + 1] == str(folder / "Snakefile")
    assert commands[0][commands[0].index("--profile") + 1] == str(folder / "profile")
    assert commands[0][commands[0].index("--workflow-profile") + 1] == "none"


def test_no_setting_of_snakemake_reaches_the_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SNAKEMAKE_PROFILE", "/bad/profile")
    monkeypatch.setenv("SNAKEMAKE_LATENCY_WAIT", "5")
    monkeypatch.setenv("HYDRO_FETCH_UNRELATED", "kept")
    seen: dict[str, Any] = {}

    class Done:
        returncode = 7

    def fake_run(command: Any, env: Any, check: Any) -> Done:
        seen["command"], seen["env"], seen["check"] = command, env, check
        return Done()

    monkeypatch.setattr(machine.subprocess, "run", fake_run)
    folder = tmp_path / "start"
    assert machine.run_engine(folder) == 7
    assert seen["command"] == machine.engine_command(folder)
    assert not [name for name in seen["env"] if name.startswith("SNAKEMAKE_")]
    assert seen["env"]["HYDRO_FETCH_UNRELATED"] == "kept"
    assert seen["env"]["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)
    assert seen["check"] is False


def test_the_engine_environment_keeps_the_path_and_puts_this_python_first() -> None:
    env = machine.engine_environment({"SNAKEMAKE_PROFILE": "/bad", "PATH": "/usr/bin", "HOME": "/home/x"})
    assert env == {
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin"]),
        "HOME": "/home/x",
    }
    bare = machine.engine_environment({"SNAKEMAKE_CORES": "9"})
    assert bare == {"PATH": os.pathsep.join([str(Path(sys.executable).parent), os.defpath])}
