"""A run that is killed at the second of three products, and the run that starts again."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hydro_fetch.normalization import command
from hydro_fetch.product.record import SIDECAR_SUFFIX
from tests.normalization.test_command import DAYS, HOURS, arguments
from tests.normalization.test_normalize import World, snapshot

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

ROOT = Path(__file__).resolve().parents[2]

# The command in a process of its own that ends without any clean-up at one point of the second
# product: while data is written, before the record has its name, between record and product, or
# after the product has its name.
_KILLED = """
import os, sys
from pathlib import Path
import numpy as np
from hydro_fetch.normalization import command, sources, values
from hydro_fetch.product import options

registry, folder, point, *arguments = sys.argv[1:]
options.REGISTRY_PATH, sources._FOLDER = Path(registry), Path(folder)
replace, clean = os.replace, values._clean

def cleaned(field, time, files, **kwargs):
    if point == "data" and np.datetime64(time, "D") == np.datetime64("2024-01-02"):
        os._exit(9)
    return clean(field, time, files, **kwargs)

def replaced(source, destination):
    name = Path(destination).name
    second = name.startswith("20240102.")
    record = name.endswith(".provenance.json")
    if second and (point == "record" and record or point == "between" and not record):
        os._exit(9)
    replace(source, destination)
    if second and point == "after" and not record:
        os._exit(9)

values._clean, os.replace = cleaned, replaced
sys.exit(command.main(arguments))
"""


@pytest.mark.parametrize("format", ["zarr", "netcdf"])
@pytest.mark.parametrize("point", ["data", "record", "between", "after"])
def test_a_new_start_after_a_kill_ends_with_three_products_and_leaves_finished_ones(
    tmp_path, monkeypatch, capsys, format, point
):
    world = World(tmp_path, monkeypatch)
    for day in DAYS:
        world.grib("mrms_v12", day, HOURS)
    args = arguments(world, tmp_path, format)
    suffix = "nc" if format == "netcdf" else "zarr"
    first, second, third = (tmp_path / "out" / "rain" / f"{day:%Y%m%d}.{suffix}" for day in DAYS)

    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            _KILLED,
            str(tmp_path / "setup" / "options.yaml"),
            str(world.setup.folder),
            point,
            *args,
        ],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=100,
    )

    assert killed.returncode == 9, killed.stderr
    record = Path(f"{second}{SIDECAR_SUFFIX}")
    assert (second.exists(), record.exists()) == {
        "data": (False, False),
        "record": (False, False),
        "between": (False, True),
        "after": (True, True),
    }[point]
    assert first.exists() and not third.exists()
    finished = [first, second] if point == "after" else [first]
    before = [snapshot(path) for path in finished]

    assert command.main(args) == 0

    printed = capsys.readouterr().out
    assert printed.count(": already made\n") == len(finished)
    assert [snapshot(path) for path in finished] == before
    for path in (first, second, third):
        assert path.exists() and Path(f"{path}{SIDECAR_SUFFIX}").exists()
        hidden = path.parent / ".hydro-fetch" / path.name
        assert not (hidden / "new").exists() and not (hidden / "replacing").exists()
