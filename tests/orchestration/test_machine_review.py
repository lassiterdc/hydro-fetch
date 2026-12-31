"""Review of the machine file and profile: the large job's two memory limits, and empty settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.orchestration import machine
from hydro_fetch.orchestration.work import Unit, Work

LARGE = "1_job_many_srun_tasks"
SLURM = {"account": "quinnlab", "partition": "standard"}


def _settings(tmp_path: Path, run: dict[str, Any], mode: machine.Mode) -> machine.Settings:
    path = tmp_path / "machine.yaml"
    path.write_text(yaml.safe_dump({"run": run, "slurm": SLURM}), encoding="utf-8")
    return machine.read_settings(path, mode, ["src"])


def _cluster(**changes: Any) -> dict[str, Any]:
    large = {"cores": 96, "memory": "768 GB", "time": "P7D", "main_process": {"memory": "4 GB"}}
    run = {
        "image": "/images/hydro-fetch.sif",
        "step": {"time": "PT8H", "memory": "64 GB"},
        "modes": {
            "batch_job": {"main_process": {"time": "P3D", "memory": "4 GB"}},
            LARGE: large,
        },
    }
    return run | changes


def test_the_step_memory_limits_one_step_and_not_what_the_steps_share(tmp_path: Path) -> None:
    chosen = _settings(tmp_path, _cluster(), LARGE)
    unit = Unit(name="u1", source="src", fetch="p.m:f", delete="p.m:d", memory=64_000 * 10**6, size=1)
    profile = yaml.safe_load(machine.write_profile(chosen, LARGE, Work((unit,), (), False)))
    assert profile["resources"] == ["mem_mb=764000"]

    over = Unit(name="u1", source="src", fetch="p.m:f", delete="p.m:d", memory=64_001 * 10**6, size=1)
    with pytest.raises(ConfigurationError) as raised:
        machine.write_profile(chosen, LARGE, Work((over,), (), False))
    assert [problem.where for problem in raised.value.problems] == ["units.u1.memory"]


@pytest.mark.parametrize(
    ("changes", "place"),
    [
        ({"raw_limit": None}, "run.raw_limit"),
        ({"requests_per_source": None}, "run.requests_per_source"),
        (
            {"modes": {"batch_job": {"simultaneous_jobs": None, "main_process": {"time": "P3D", "memory": "4 GB"}}}},
            "run.modes.batch_job.simultaneous_jobs",
        ),
    ],
)
def test_a_limit_written_without_a_value_is_refused_and_not_read_as_no_limit(
    tmp_path: Path, changes: dict[str, Any], place: str
) -> None:
    """The machine file schema allows a limit to be left out, and allows no empty value."""
    with pytest.raises(ConfigurationError) as raised:
        _settings(tmp_path, _cluster(**changes), "batch_job")
    assert f"{tmp_path / 'machine.yaml'}: {place}" in [problem.where for problem in raised.value.problems]
