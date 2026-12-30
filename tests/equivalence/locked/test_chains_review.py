"""Reviewer's tests of the three chains (DR-14).

The new half of a chain waits like any other test, and it is not the table entry of one of the
chain's legacy items: that entry serves the item's own test, which builds other inputs and names
other outputs.
"""

from __future__ import annotations

import contextlib
import dataclasses
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.equivalence import failure_report as report
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import register, release_check

from ..corpus import chains

ROOT = Path(__file__).resolve().parents[3]


def test_an_item_entry_leaves_the_chain_waiting(tmp_path):
    for name in ("src", "tests", "_old_code_to_refactor"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    (tmp_path / "tests/equivalence/new_code/resampling.py").write_text(
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n\n"
        f'@entry("{chains.DB_ROW}")\n'
        "def compute(inputs):\n"
        "    return {}\n",
        encoding="utf-8",
    )
    for git in (["init", "-q"], ["add", "-A"]):  # citations are cut from tracked files
        subprocess.run(["git", "-C", str(tmp_path), *git], check=True)
    command = [sys.executable, "-m", "hydro_fetch.equivalence.environment", "run", "--", "-m", "pytest"]
    command += ["tests/equivalence/corpus/chains.py", "-q", "-p", "no:cacheprovider"]
    command += ["-k", "test_chain_hourly_to_daily_totals"]
    result = subprocess.run(
        command,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": "src"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    assert "1 xfailed" in result.stdout


def test_a_released_chain_does_not_run_an_item_entry_as_its_new_half(monkeypatch):
    called = []
    found = red.Entry(chains.DB_ROW, lambda inputs: called.append(inputs) or {}, False)
    monkeypatch.setattr(red, "find", lambda *args, **kwargs: found)
    monkeypatch.setattr(chains, "all_systems_released", lambda *args, **kwargs: True)
    new = inspect.getclosurevars(chains.test_chain_hourly_to_daily_totals).nonlocals["new"]
    with contextlib.suppress(report.NotRegisteredError):
        new({})
    assert called == []


def test_the_daily_files_grid_is_an_output_of_the_totals_chain(tmp_path):
    picker = inspect.unwrap(chains.test_chain_hourly_to_daily_totals)

    def outputs(name, daily_latitude):
        def write(path, times, latitude):
            coords = {"time": pd.to_datetime(times), "latitude": latitude, "longitude": [260.0, 261.0]}
            data = np.ones((len(times), 2, 2))
            xr.Dataset({"rainrate": (("time", "latitude", "longitude"), data)}, coords).to_netcdf(path)
            return str(path)

        return picker(
            {
                "f_out_nc_hrly": write(tmp_path / f"{name}_h.nc", ["2015-06-01T00:00"], [30.0, 31.0]),
                "f_out_nc_daily": write(tmp_path / f"{name}_d.nc", ["2015-06-01"], daily_latitude),
            }
        )

    right = outputs("right", [30.0, 31.0])
    flipped = outputs("flipped", [31.0, 30.0])
    assert any(not np.array_equal(right[key], flipped[key]) for key in right)


def test_a_chain_table_file_is_accepted():
    """DR-14: new code for the chains comes from new_code/chains.py, so that file must not be refused."""
    known = register.systems(ROOT)

    def check(folder):
        table = folder / "tests/equivalence/new_code/chains.py"
        table.parent.mkdir(parents=True)
        table.write_text("", encoding="utf-8")
        red.check_tables(folder, known)

    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder))


def test_a_release_of_one_system_does_not_count_a_chain_that_names_unreleased_systems(monkeypatch):
    """DR-14: a chain counts for a release only when every system it names is released."""
    released = "normalization"  # the system of the daily combination chain's cited item
    records = [dataclasses.replace(r, complete=r.name == released) for r in register.system_records(ROOT)]
    monkeypatch.setattr(register, "system_records", lambda root: records)
    rows = release_check._rows(ROOT)
    tests, errors = release_check._declared_tests(ROOT, register.systems(ROOT), {r.key: r.system for r in rows})
    assert not errors
    scope = {r.key for r in rows if r.verdict == "scope-in" and r.system == released}
    own = sum(1 for t in tests if t.item in scope and not t.test.startswith("test_chain_"))
    report = red.RunReport.empty([r.name for r in records])
    report.systems[released]["passed"] = own  # every item test passed; only the chain is waiting
    passed = {(t.source.removesuffix(".py"), t.test): "passed" for t in tests if t.system == released}
    monkeypatch.setattr(release_check, "_junit_outcomes", lambda root: (passed, None))

    stops = release_check.decide(ROOT, report).stops

    assert not [s for s in stops if "did not run" in s], stops
