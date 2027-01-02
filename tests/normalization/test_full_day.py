"""One full day of two-minute MRMS on the full grid, downloaded, written and removed again.

Runs only with ``HYDRO_FETCH_LIVE=1``. It downloads about 650 MB and needs 2 GB on disk.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.plan import make_plan, write_plan
from hydro_fetch.acquisition.retrieve import delete_unit, retrieve_unit
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import resolve_request
from tests.query.test_request import fetch, project

pytestmark = pytest.mark.skipif(os.environ.get("HYDRO_FETCH_LIVE") != "1", reason="set HYDRO_FETCH_LIVE=1")

DAY = date(2024, 9, 27)
MOST_MEMORY = 6 * 10**9
ROOT = Path(__file__).resolve().parents[2]


def test_a_full_day_is_written_with_at_most_6_gb():
    adapter = adapter_for("mrms_v12")
    registry = load_registry()
    entry = {"quantity": "rainfall_rate", "datasets": ["mrms_v12"], "class": "grid", "timestep": "PT2M", "steps": []}
    data = fetch(extent="full_domain", time={"first": str(DAY), "last": str(DAY)}, products={"rain": entry})
    # Not ``tmp_path``, which pytest keeps when a test fails.
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        root, out = folder / "raw", folder / "out"
        listing, found = look_up(
            adapter, DAY, DAY, root=root, run="live", folder=folder / "found", now=datetime.now(UTC)
        )
        request = resolve_request(project(folder, data, registry), [listing], registry=registry)
        plan = make_plan(request, [found], {"rain": [DAY]})
        request.save(folder / "request.json")
        write_plan(plan, folder / "plan.json")
        with claimed(root, "live"):
            try:
                for unit in plan["units"]:
                    retrieve_unit(adapter, unit, root=root, run="live", job="test", keep=False, simultaneous=4)
                arguments = {
                    "request": folder / "request.json",
                    "label": "rain",
                    "plan": folder / "plan.json",
                    "root": root,
                    "output": out,
                    "format": "zarr",
                    "run": "live",
                    "cores": 4,
                }
                command = [sys.executable, "-m", "hydro_fetch.normalization.command"]
                command += [text for name, value in arguments.items() for text in (f"--{name}", str(value))]
                started = time.monotonic()
                with (folder / "printed.txt").open("w+") as printed:
                    process = subprocess.Popen(
                        command,
                        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                        stdout=printed,
                        stderr=subprocess.STDOUT,
                    )
                    # The peak memory of this one process.
                    _, status, used = os.wait4(process.pid, 0)
                    process.returncode = os.waitstatus_to_exitcode(status)
                    printed.seek(0)
                    assert process.returncode == 0, printed.read()
                seconds = time.monotonic() - started
                product = out / "rain" / f"{DAY:%Y%m%d}.zarr"
                stored = [path for path in product.rglob("*") if path.is_file()]
                memory = used.ru_maxrss * 1024
                size = sum(path.stat().st_size for path in stored)
                print(
                    f"\n{sum(len(unit['files']) for unit in plan['units'])} files, {seconds:.0f} s, "
                    f"{memory / 10**9:.2f} GB of memory, {size / 10**6:.0f} MB in {len(stored)} files"
                )
                record = json.loads(Path(f"{product}.provenance.json").read_text(encoding="utf-8"))
                assert record["@graph"]
                assert memory <= MOST_MEMORY
            finally:
                for unit in plan["units"]:
                    delete_unit(unit, root=root, run="live")
        assert not list(root.rglob("*.gz"))
