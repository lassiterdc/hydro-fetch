"""The settings for running, from the machine file, and how Snakemake is started with them."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import ValidationError

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.orchestration.work import Work, megabytes, requests_of
from hydro_fetch.query import rules
from hydro_fetch.query.machine_file import BatchJob, LargeJob, Local, Modes, Settings

__all__ = ["Settings", "engine_command", "engine_environment", "read_settings", "run_engine", "write_profile"]

Mode = Literal["local", "batch_job", "1_job_many_srun_tasks"]


def _supported(modes: Modes) -> list[str]:
    return [name for name in get_args(Mode) if _mode(modes, name) is not None]


def _mode(modes: Modes, name: str) -> Local | BatchJob | LargeJob | None:
    if name == "1_job_many_srun_tasks":
        return modes.large_job
    if name in ("local", "batch_job"):
        return getattr(modes, name)
    return None


def _message(item: Mapping[str, Any]) -> str:
    message = str(item["msg"])
    prefix = "Value error, "
    return message[len(prefix) :] if message.startswith(prefix) else message


def read_settings(path: Path, mode: Mode, sources: Collection[str]) -> Settings:
    """Read what a machine file says about running, for ``mode`` and the ``sources`` the package knows."""
    path = Path(path)
    content = yaml.safe_load(path.read_text(encoding="utf-8"))
    part = {name: content[name] for name in ("run", "slurm") if isinstance(content, Mapping) and name in content}
    try:
        settings = Settings.model_validate(part)
    except ValidationError as error:
        problems = []
        for item in error.errors():
            loc = ".".join(str(part) for part in item["loc"])
            problems.append(Problem(f"{path}: {loc}" if loc else str(path), _message(item), item.get("input")))
        raise ConfigurationError(problems) from None
    problems = []
    run = settings.run
    supported = _supported(run.modes)
    if mode not in supported:
        problems.append(Problem("mode", f"this machine supports {', '.join(supported) or 'no mode'}", mode))
    problems.extend(
        Problem(f"{path}: {'.'.join(loc)}", message, value)
        for loc, message, value in rules.run("machine", rules.Reading(part))
    )
    for name in sorted((run.requests_per_source or {}).keys() - {"default", *sources}):
        problems.append(Problem(f"{path}: run.requests_per_source.{name}", "no source has this name", name))
    if problems:
        raise ConfigurationError(problems)
    return settings


def write_profile(settings: Settings, mode: Mode, work: Work) -> str:
    """The profile Snakemake is started with. Refuses work the machine cannot do.

    Memory is compared in the whole megabytes a step asks Snakemake for.
    """
    run = settings.run
    chosen = _mode(run.modes, mode)
    if chosen is None:
        supported = _supported(run.modes)
        raise ConfigurationError([Problem("mode", f"this machine supports {', '.join(supported) or 'no mode'}", mode)])
    # `read_settings` has refused a cluster mode without its settings.
    step, slurm = run.step, settings.slurm
    if isinstance(chosen, Local):
        cores, shared = chosen.cores, chosen.memory
        most = shared
    elif isinstance(chosen, LargeJob):
        assert step is not None
        # The main process stands in the job as well: it keeps one core and its share of the memory.
        cores, shared = chosen.cores - 1, chosen.memory - chosen.main_process.memory
        most = min(shared, step.memory)
    else:
        assert step is not None
        cores, shared, most = None, None, step.memory
    asked: dict[str, int] = {}
    problems = []
    if run.requests_per_source is not None:
        default = run.requests_per_source["default"]
        asked = {unit.source: run.requests_per_source.get(unit.source, default) for unit in work.units}
    for kind, items in (("units", work.units), ("tasks", work.tasks)):
        for item in items:
            if cores is not None and item.cores > cores:
                problems.append(Problem(f"{kind}.{item.name}.cores", f"at most {cores} here", item.cores))
            if megabytes(item.memory) > most:
                problems.append(Problem(f"{kind}.{item.name}.memory", f"at most {most} MB here", item.memory))
    for unit in work.units:
        if unit.requests > asked.get(unit.source, unit.requests):
            problems.append(Problem(f"units.{unit.name}.requests", f"at most {asked[unit.source]} here", unit.requests))
    if problems:
        raise ConfigurationError(problems)
    limits = {requests_of(name): number for name, number in sorted(asked.items())}
    profile: dict[str, Any] = {"keep-going": True, "rerun-triggers": ["mtime"], "printshellcmds": True}
    if isinstance(chosen, BatchJob):
        assert step is not None and slurm is not None
        # Deletions run beside the main process, one at a time, and are no jobs of the cluster.
        profile |= {
            "executor": "slurm",
            "jobs": chosen.simultaneous_jobs or "unlimited",
            "local-cores": 1,
            "latency-wait": 60,
            "default-resources": [
                f"slurm_account='{slurm.account}'",
                f"slurm_partition='{slurm.partition}'",
                f"runtime={step.time}",
            ],
        }
    else:
        profile["cores"] = cores
        assert shared is not None
        limits["mem_mb"] = shared
    if limits:
        profile["resources"] = [f"{name}={number}" for name, number in limits.items()]
    return yaml.safe_dump(profile, sort_keys=True)


def engine_command(folder: Path) -> list[str]:
    """Start Snakemake on the workflow file and the profile of ``folder``, and on no other profile."""
    return [
        sys.executable,
        "-m",
        "snakemake",
        "--snakefile",
        str(folder / "Snakefile"),
        "--directory",
        str(folder),
        "--profile",
        str(folder / "profile"),
        "--workflow-profile",
        "none",
    ]


def engine_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """The environment without any setting of Snakemake, and with this Python first."""
    kept = {name: value for name, value in environment.items() if not name.startswith("SNAKEMAKE_")}
    return kept | {"PATH": os.pathsep.join([str(Path(sys.executable).parent), kept.get("PATH", os.defpath)])}


def run_engine(folder: Path) -> int:
    """Run Snakemake to its end. After a halt the steps that are ready still start, and end at once."""
    return subprocess.run(engine_command(folder), env=engine_environment(os.environ), check=False).returncode
