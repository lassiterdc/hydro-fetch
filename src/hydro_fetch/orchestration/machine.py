"""The settings for running, from the machine file, and how Snakemake is started with them."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.orchestration.work import Work, megabytes, requests_of

__all__ = ["Settings", "engine_command", "engine_environment", "read_settings", "run_engine", "write_profile"]

Mode = Literal["local", "batch_job", "1_job_many_srun_tasks"]
_MEGABYTES = {"MB": 1, "GB": 10**3, "TB": 10**6}
_SIZE = re.compile(r"([1-9][0-9]*) (MB|GB|TB)")
_TIME = re.compile(r"P(?:([1-9][0-9]*)D|T([1-9][0-9]*)H|T([1-9][0-9]*)M)")


def _size(value: Any) -> int:
    match = _SIZE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("must be a whole number, a space and MB, GB or TB, such as '48 GB'")
    return int(match[1]) * _MEGABYTES[match[2]]


def _time(value: Any) -> int:
    match = _TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("must be whole days, hours or minutes, such as 'P3D', 'PT8H' or 'PT30M'")
    return sum(int(number or 0) * minutes for number, minutes in zip(match.groups(), (1440, 60, 1), strict=True))


def _image(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.endswith("/")
        or "//" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or any(part in (".", "..") for part in value.split("/"))
    ):
        raise ValueError("must be an absolute path with no '.', '..' or control character, and no slash at the end")
    return value


Megabytes = Annotated[int, BeforeValidator(_size)]
Minutes = Annotated[int, BeforeValidator(_time)]
Count = Annotated[int, Field(ge=1, strict=True)]
Image = Annotated[str, BeforeValidator(_image)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def _stated(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("must have a value or be left out")
        return value


class Share(_Part):
    """The memory kept for the main process inside the one large job."""

    memory: Megabytes


class Job(_Part):
    time: Minutes
    memory: Megabytes


class Local(_Part):
    cores: Count
    memory: Megabytes


class BatchJob(_Part):
    simultaneous_jobs: Count | None = None
    main_process: Job


class LargeJob(Job):
    cores: Count
    main_process: Share


class Modes(_Part):
    local: Local | None = None
    batch_job: BatchJob | None = None
    large_job: LargeJob | None = Field(default=None, alias="1_job_many_srun_tasks")

    @model_validator(mode="after")
    def _at_least_one(self) -> Modes:
        if self.local is None and self.batch_job is None and self.large_job is None:
            raise ValueError("must name at least one mode")
        return self


class Run(_Part):
    modes: Modes
    raw_limit: Megabytes | None = None
    requests_per_source: dict[str, Count] | None = None
    image: Image | None = None
    step: Job | None = None


class Slurm(_Part):
    account: str = Field(min_length=1)
    partition: str = Field(min_length=1)


class Settings(_Part):
    """The part of a machine file that says how to run there."""

    run: Run
    slurm: Slurm | None = None

    @property
    def raw_bytes(self) -> int | None:
        """The limit on raw files on disk, in bytes, or None where the machine states none."""
        return None if self.run.raw_limit is None else self.run.raw_limit * 10**6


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
    requests = run.requests_per_source
    if requests is not None and "default" not in requests:
        problems.append(Problem(f"{path}: run.requests_per_source.default", "must be stated", None))
    for name in sorted((requests or {}).keys() - {"default", *sources}):
        problems.append(Problem(f"{path}: run.requests_per_source.{name}", "no source has this name", name))
    if set(supported) - {"local"}:
        for where, value in (("run.image", run.image), ("run.step", run.step), ("slurm", settings.slurm)):
            if value is None:
                problems.append(Problem(f"{path}: {where}", "a cluster mode needs it", None))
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
    step, slurm = run.step, settings.slurm
    missing = []
    if not isinstance(chosen, Local):
        if step is None:
            missing.append(Problem("run.step", "a cluster mode needs it", None))
        if isinstance(chosen, BatchJob) and slurm is None:
            missing.append(Problem("slurm", "a cluster mode needs it", None))
    if missing:
        raise ConfigurationError(missing)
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
        default = run.requests_per_source.get("default")
        if default is None:
            problems.append(Problem("run.requests_per_source.default", "must be stated", None))
        else:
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
