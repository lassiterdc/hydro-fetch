"""Review test of the two-machine probe: a used directory must not turn into a verdict."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from hydro_fetch.acquisition import claim_check

_SRC = Path(__file__).resolve().parents[2] / "src"


def _run_both_ranks(directory: Path, starts: int) -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(_SRC), env.get("PYTHONPATH")]))
    processes = [
        subprocess.Popen(
            [sys.executable, "-m", "hydro_fetch.acquisition.claim_check", "run", str(directory)]
            + ["--rank", str(rank), "--starts", str(starts)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for rank in (0, 1)
    ]
    for process in processes:
        process.wait(timeout=60)


def test_a_second_run_in_a_used_directory_never_reads_as_not_supported(tmp_path):
    directory = tmp_path / "probe"
    _run_both_ranks(directory, 5)
    _run_both_ranks(directory, 5)
    # Stand in for the second machine of the cluster, which has another host name.
    path = directory / "result-1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["host"] = "another-host"
    path.write_text(json.dumps(data), encoding="utf-8")
    # The stores the first run left claimed are not fresh, so they say nothing about the file system.
    assert claim_check.summarize(directory).text != "not supported"
