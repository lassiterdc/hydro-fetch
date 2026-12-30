"""Tests of the time zone data in either locked environment.

The locked test environment finds ``EST`` through the ``tzdata`` package of its lock, and the
old environment finds it through ``tzdata`` for Python and through ``pytz`` for pandas. The tide
gage text of the corpus runs here and gives the value stored for the side of the environment.
In the test environment it stops when ``tzdata`` is hidden in a child process.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import zoneinfo
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import lift_runner, reference_values

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "tests" / "equivalence" / "corpus"
TIDE_GAGE = "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273"


def _side() -> str:
    """The stored side of the environment this process runs in."""
    return "old" if env.current_name() == "old" else "today"


def _locked() -> bool:
    """True when this interpreter matches the lock of the environment it names."""
    try:
        return not env.compare(env.current_name())
    except Exception:
        return False


requires_locked = pytest.mark.skipif(not _locked(), reason="this interpreter is not the matching locked environment")


def python_zone_source() -> str:
    """Where Python's zoneinfo takes ``EST``: a zone folder, ``tzdata``, or ``none``."""
    for folder in zoneinfo.TZPATH:
        if (Path(folder) / "EST").is_file():
            return folder
    if importlib.util.find_spec("tzdata") is not None:
        return "tzdata"
    return "none"


def pandas_zone_source() -> str:
    """The package pandas localizes ``EST`` through, read from the tzinfo it builds."""
    stamp = pd.Timestamp("2020-01-01").tz_localize("EST")
    zone = stamp.tzinfo
    module = type(zone).__module__
    if module == "pytz" or module.startswith("pytz."):
        return "pytz"
    if isinstance(zone, zoneinfo.ZoneInfo):
        return python_zone_source()
    return module


@requires_locked
def test_python_finds_est_and_names_its_package():
    zone = zoneinfo.ZoneInfo("EST")
    offset = datetime(2020, 1, 1, tzinfo=zone).utcoffset()
    assert offset is not None and offset.total_seconds() == -5 * 3600
    assert python_zone_source() == "tzdata"


@requires_locked
def test_pandas_finds_est_and_names_its_package():
    stamp = pd.Timestamp("2020-01-01").tz_localize("EST")
    assert stamp.utcoffset() == pd.Timedelta(hours=-5)
    expected = "pytz" if _side() == "old" else "tzdata"
    assert pandas_zone_source() == expected


CORPUS_MODULES = ("normalization.py", "shared.py")


def _tide_gage_targets(side: str):
    targets = []
    for name in CORPUS_MODULES:
        module = reference_values.load_module_file(CORPUS / name, prefix=f"_time_zones_corpus_{name}")
        targets += [
            target for target in module.EXPECTED if target.declaration.item == TIDE_GAGE and target.side == side
        ]
    assert targets, f"the corpus declares no tide gage target for the {side} side"
    return targets


@requires_locked
def test_the_tide_gage_text_gives_its_stored_value():
    side = _side()
    for target in _tide_gage_targets(side):
        stored = reference_values.load(ROOT, target.declaration.item, target.case, side)
        assert not stored.unverified, f"{target.case}.{side} is unverified: {stored.error}"
        assert stored.outputs is not None
        runner = target.runner or lift_runner.run_lift
        result = runner(ROOT, target.declaration, target.picker, case=target.case, unedited=side == "old")
        kinds = reference_values.compare_old(dict(stored.outputs), dict(result.outputs))
        wrong = {name: kind for name, kind in kinds.items() if kind != reference_values.IDENTICAL}
        assert not wrong, f"{target.case}.{side}: {wrong}"


CHILD = """\
import importlib.abc
import sys
import zoneinfo
from pathlib import Path


class Hide:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "tzdata" or fullname.startswith("tzdata."):
            raise ImportError("tzdata is hidden")
        return None


sys.meta_path.insert(0, Hide())
root = Path.cwd()
sys.path.insert(0, str(root))
from hydro_fetch.equivalence import lift_runner, reference_values

item = sys.argv[1]
targets = [
    target
    for name in ("normalization.py", "shared.py")
    for target in reference_values.load_module_file(
        root / "tests" / "equivalence" / "corpus" / name, prefix=f"_time_zones_hidden_{name}"
    ).EXPECTED
    if target.declaration.item == item and target.side == "today"
]
if not targets:
    print("no tide gage target")
    raise SystemExit(2)
for target in targets:
    runner = target.runner or lift_runner.run_lift
    try:
        runner(root, target.declaration, target.picker, case=target.case)
    except zoneinfo.ZoneInfoNotFoundError:
        continue
    except Exception as error:
        print(f"{target.case}: stopped with {type(error).__name__}: {error}")
        raise SystemExit(1)
    print(f"{target.case}: the text ran without tzdata")
    raise SystemExit(1)
print("stopped")
"""


@requires_locked
def test_the_tide_gage_text_stops_when_tzdata_is_hidden():
    if env.current_name() == "old":
        pytest.skip("the old environment takes its time zones from pytz")
    completed = subprocess.run(
        [sys.executable, "-c", CHILD, TIDE_GAGE],
        cwd=ROOT,
        env={**os.environ, "PYTHONTZPATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "stopped" in completed.stdout


def test_old_environment_accepts_the_recorded_calculation_settings():
    """`Settings.calculation_for(name)` is what a test applies in that environment, so the old xarray must take it."""
    if env.needs_build("old"):
        pytest.skip("the old environment is not built")
    program = (
        "import xarray\n"
        "from hydro_fetch.equivalence import environment as env\n"
        "xarray.set_options(**env.read_settings().calculation_for('old')['xarray'])\n"
    )
    completed = subprocess.run(
        [str(env.environment_path("old") / "bin" / "python"), "-c", program],
        env=env.process_environment("old"),
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
