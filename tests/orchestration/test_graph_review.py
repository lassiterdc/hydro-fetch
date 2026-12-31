"""The written workflow under Snakemake itself: values arrive unchanged, and a repeat is taken."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from hydro_fetch.orchestration.graph import write_workflow
from hydro_fetch.orchestration.space import find_order
from hydro_fetch.orchestration.steps import Call, settle
from hydro_fetch.orchestration.work import Task, Unit, Work

ROOT = Path(__file__).parents[2]
# Text that a shell or Snakemake would rewrite if it were not quoted on the way.
ODD = "{day} {x}} 'one' \"two\" $HOME `id` é"


def receive(call: Call) -> None:
    """Note what arrived, and fail the first download once."""
    seen = Path(call.values["seen"])
    with seen.open("a", encoding="utf-8") as notes:
        notes.write(json.dumps([call.label, call.values["odd"]]) + "\n")
    if len(seen.read_text(encoding="utf-8").splitlines()) == 1:
        raise OSError("once")


def test_the_written_workflow_runs_and_hands_over_its_values(tmp_path):
    seen = tmp_path / "seen"
    values = {"odd": ODD, "seen": str(seen)}
    call = f"{__name__}:receive"
    work = Work(
        units=(Unit("a", "radar", call, call, memory=1, size=1, values=values, repeats=1),),
        tasks=(Task("day", call, "/store/day", memory=1, units=("a",), values=values),),
        keep_raw=False,
    )
    workflow = write_workflow(work, find_order(work, None))
    (tmp_path / "Snakefile").write_text(workflow.text, encoding="utf-8")

    environment = {name: value for name, value in os.environ.items() if not name.startswith("SNAKEMAKE_")}
    environment["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), environment["PATH"]])
    environment["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT)])
    environment["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    done = subprocess.run(
        [sys.executable, "-m", "snakemake", "--cores", "1", "--workflow-profile", "none"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert [ending.state for ending in settle(tmp_path, workflow.steps)] == ["done"] * 3
    arrived = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()]
    assert arrived == [["a", ODD], ["a", ODD], ["day", ODD], ["a", ODD]]
