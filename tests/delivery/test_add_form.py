"""A delivery form is added by one profile entry and one module, and no existing file changes."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from hydro_fetch.product import options

from . import products

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "src" / "hydro_fetch"
PROFILE = "product/profile.yaml"
NEW_MODULE = "delivery/plain.py"
FORMAT = "plain"

MODULE_SOURCE = '''"""A made-up delivery form that writes one plain text file."""

from __future__ import annotations

from pathlib import Path

import xarray as xr

from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.delivery.form import Form

__all__ = ["FORMAT", "FORMS", "check", "read", "write"]

FORMAT = "plain"


def check(data: xr.Dataset, fields: dict[str, object], settings: dict[str, object]) -> None:
    """Refuse a request whose label is not accepted."""
    if settings.get("label") == "refuse":
        raise DeliveryError("label refuse is not accepted")


def write(data: xr.Dataset, path: str | Path, *, fields: dict[str, str], record: str) -> None:
    """Write one row per time and feature as tab-separated text."""
    names = [str(name) for name in data.data_vars]
    lines = ["\\t".join(["time", "feature", *names])]
    if names:
        for stamp in data.indexes["time"]:
            for feature in data["feature"].values:
                values = [repr(float(data[name].sel(time=stamp, feature=feature))) for name in names]
                lines.append("\\t".join([str(stamp), str(feature), *values]))
    Path(path).write_text("\\n".join(lines) + "\\n", encoding="utf-8")


def read(path: str | Path) -> xr.Dataset:
    raise NotImplementedError


FORMS = {FORMAT: Form(settings=("label",), check=check)}
'''

CHILD = """
import json
import sys
from pathlib import Path

import hydro_fetch

spec = json.loads(sys.argv[1])
assert Path(hydro_fetch.__file__).resolve().is_relative_to(Path(spec["copy"]).resolve()), hydro_fetch.__file__

from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product.emit import RunContext

run = RunContext("code", "config")
target = Path(spec["target"])
written = deliver(spec["source"], "plain", target, spec["settings"], run_context=run)
assert written == target, written
lines = target.read_text(encoding="utf-8").splitlines()
assert lines[0] == "time\\tfeature\\twater", lines[0]
assert lines[1] == "2024-01-01 00:00:00\\tA\\t1.0", lines[1]
assert Path(str(target) + ".provenance.json").is_file()


def refused(settings, word):
    try:
        deliver(spec["source"], "plain", Path(spec["target"] + "-refused"), settings, run_context=run)
    except DeliveryError as exc:
        assert word in str(exc), str(exc)
    else:
        raise AssertionError(f"expected a refusal naming {word}")


refused({**spec["settings"], "label": "refuse"}, "label refuse")
refused({**spec["settings"], "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"]}, "run_period")
refused({key: value for key, value in spec["settings"].items() if key != "label"}, "label")
"""


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """Point the option registry at a copy that registers a supported source dataset."""
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def _digests(package: Path) -> dict[str, str]:
    return {
        path.relative_to(package).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in package.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _copy_package(tmp_path: Path) -> Path:
    root = tmp_path / "copy"
    shutil.copytree(PACKAGE, root / "hydro_fetch", ignore=shutil.ignore_patterns("__pycache__"))
    return root


def _add_form(package: Path) -> None:
    (package / NEW_MODULE).write_text(MODULE_SOURCE, encoding="utf-8")
    profile_path = package / PROFILE
    document = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    major, minor = document["version"].split(".")
    document["version"] = f"{major}.{int(minor) + 1}"
    document["formats"][FORMAT] = {
        "text": "an entry of a test",
        "channel_class": "sidecar_only",
        "writer": "hydro_fetch.delivery.plain:write",
        "reader": "hydro_fetch.delivery.plain:read",
    }
    profile_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def test_a_form_is_added_by_one_profile_entry_and_one_module(tmp_path):
    root = _copy_package(tmp_path)
    package = root / "hydro_fetch"
    before = _digests(package)
    _add_form(package)

    source = products.source(tmp_path / "source.nc")
    spec = {
        "copy": str(root),
        "source": str(source),
        "target": str(tmp_path / "out"),
        "settings": {"units": "m", "clock": "UTC", "label": "ok"},
    }
    search = os.pathsep.join(filter(None, (str(root), os.environ.get("PYTHONPATH"))))
    result = subprocess.run(
        [sys.executable, "-c", CHILD, json.dumps(spec)],
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": search, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert Path(spec["target"]).is_file()
    assert Path(spec["target"] + ".provenance.json").is_file()
    after = _digests(package)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    assert changed == {PROFILE, NEW_MODULE}
