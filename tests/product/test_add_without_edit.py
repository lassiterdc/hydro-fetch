"""Adding an option, a dataset, a class or an axis role edits a data file and no code.

Each case copies the package, records a digest of every file, makes the addition in the copy and
then, in a child process that imports the copy, emits an artifact, reads it back and describes it.
Only the data file, and for an option its one new module, may differ afterwards.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.product.option_paths import PATHS, OptionPath, ResultPath

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "src" / "hydro_fetch"
PROFILE = "product/profile.yaml"
OPTIONS = "product/options.yaml"
NEW_MODULE = "made_up_option.py"
BASE_DATASET = "base_dataset"
TEST_DECISION = "test_decision"
QUANTITY = "rain"

TIMES = ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]
SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
AREA = {"crs": "EPSG:4326", "geometry": SQUARE}
SPAN = {"valid_time": TIMES, "horizontal": AREA}
PHYSICAL = {
    "units": "mm",
    "quantity_kind": "amount",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}


def _rain(extent: dict[str, Any]) -> Any:
    """Return a dataset with two positions on each dimension of `extent`."""
    import numpy as np
    import xarray as xr

    dims = [dim for axis in extent for dim in (("y", "x") if axis == "horizontal" else (axis,))]
    values = np.arange(2 ** len(dims), dtype="float32").reshape((2,) * len(dims))
    return xr.Dataset({QUANTITY: (dims, values)})


def _run_test_decision(selection: str) -> tuple[Any, Any]:
    from hydro_fetch.product.options import implementation, resolve

    step = resolve(TEST_DECISION, selection)
    return implementation(step)(_rain(SPAN)), replace(step, produces=(QUANTITY,))


TEST_PATH = OptionPath("def option(data):\n    return data * 2\n", _run_test_decision)


# The child process.


def _child(spec: dict[str, Any]) -> None:
    """Emit an artifact with the copied package, read it back and describe it."""
    import numpy as np

    import hydro_fetch

    assert Path(hydro_fetch.__file__).resolve().is_relative_to(Path(spec["copy"]).resolve()), hydro_fetch.__file__

    from hydro_fetch.product.container import open_artifact
    from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
    from hydro_fetch.product.identity import SourceEntry, history, reconstruct_identity
    from hydro_fetch.product.options import load_registry, resolve_source
    from hydro_fetch.product.record import Retrieval
    from hydro_fetch.product.relation import StoreRecord, declare_relation, describe_store

    (dataset,) = resolve_source(QUANTITY, [spec["dataset"]])
    extent, decision, selection = spec["extent"], spec["decision"], spec["selection"]
    if decision is None:
        data, steps = _rain(extent), []
    else:
        path = TEST_PATH if decision == TEST_DECISION else PATHS[decision]
        if isinstance(path, ResultPath):
            fits, step = path.run(selection)
            assert fits is True, (decision, selection)
            assert (step.decision, step.option) == (decision, selection), step
            return
        data, step = path.run(selection)
        assert (step.decision, step.option) == (decision, selection), step
        steps = [step]
    variables = [str(name) for name in data.data_vars]

    artifact = Artifact(
        data,
        spec["target"],
        spec["product_class"],
        spec["format"],
        extent,
        extent,
        variables,
        physical=PHYSICAL,
        extension=spec["extension"],
    )
    source = SourceEntry(dataset, "1", load_registry().datasets[dataset].arose)
    retrieval = Retrieval(
        "https://example.org/unit",
        "2026-02-02T00:00:00Z",
        10,
        "0" * 64,
        dataset,
        "unit.grib",
        ("2026-01-01", "2026-02-01"),
        "coverage of the test dataset",
        "mark-1",
    )
    origin = FromRequest(source, [retrieval], steps, {})
    written = emit(artifact, origin=origin, run_context=RunContext("code", "config"))

    with open_artifact(written) as stored:
        for name in variables:
            assert np.array_equal(stored[name].values, data[name].values), name
        for name, value in spec["extension"].items():
            assert json.loads(stored[f"hf_{name}"].values.item()) == value, name
        held = json.loads(stored["hf_retrieved_span"].values.item())
    assert held == extent, held

    identity = reconstruct_identity(written)
    assert [entry.dataset for entry in identity.sources] == [dataset]
    assert [(entry.decision, entry.option) for entry in identity.steps] == [(s.decision, s.option) for s in steps]
    for name in variables:
        assert history(identity, name, extent).covered, name

    relation = declare_relation(identity.steps)
    assert set(extent) <= set(relation.axis_roles)
    record = StoreRecord(str(written), spec["product_class"], tuple(variables), held, identity)
    assert describe_store([record]).records == (record,)


# The parent process.


def _edit_yaml(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _dataset_entry() -> dict[str, Any]:
    return {
        "text": "an entry of a test",
        "state": "supported",
        "quantities": {
            QUANTITY: {"kind": "amount", "time": "period", "closing_file": "same_day"},
            "stage": {"kind": "amount", "time": "period", "closing_file": "same_day"},
        },
        "classes": ["grid"],
        "axes": ["valid_time", "horizontal"],
        "arose": "observed",
        "version": "1",
        "first_day": "2026-01-01",
        "grid": {"crs": "EPSG:4326", "x": [0, 1], "y": [0, 1], "nx": 2, "ny": 2},
    }


def _option_entry(module: str) -> dict[str, Any]:
    return {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "product",
        "value_version": "1",
        "implementation": f"hydro_fetch.{module}:option",
        "window_dependence": {"temporal": "independent", "spatial": "independent"},
        "margins": {"input": {"cells": 0, "days_before": 0, "days_after": 0}},
        "result_grid": {"input": "input"},
        "kinds": [
            {
                "accepts": {"input": {"kind": "amount", "time": "period"}},
                "gives": {"kind": "amount", "time": "period"},
            }
        ],
    }


def _copy_package(tmp_path: Path) -> Path:
    """Copy the package, register one dataset to emit from and return the copy's import root."""
    root = tmp_path / "copy"
    shutil.copytree(PACKAGE, root / "hydro_fetch", ignore=shutil.ignore_patterns("__pycache__"))
    _edit_yaml(root / "hydro_fetch" / OPTIONS, lambda doc: doc["datasets"].update({BASE_DATASET: _dataset_entry()}))
    return root


def _digests(package: Path) -> dict[str, str]:
    return {
        path.relative_to(package).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in package.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _add_without_edit(
    root: Path,
    change: Callable[[Path], None],
    changed: set[str],
    *,
    product_class: str = "grid",
    format: str = "netcdf",
    extent: dict[str, Any] = SPAN,
    extension: dict[str, Any] | None = None,
    dataset: str = BASE_DATASET,
    decision: str | None = None,
    selection: str | None = None,
) -> None:
    """Make `change` in the copy, use it from a child process and assert that only `changed` differ."""
    package = root / "hydro_fetch"
    before = _digests(package)
    change(package)
    spec = {
        "copy": str(root),
        "target": str(root.parent / "artifact"),
        "product_class": product_class,
        "format": format,
        "extent": extent,
        "extension": extension or {},
        "dataset": dataset,
        "decision": decision,
        "selection": selection,
    }
    search = os.pathsep.join(filter(None, (str(root), os.environ.get("PYTHONPATH"))))
    result = subprocess.run(
        [sys.executable, "-m", "tests.product.test_add_without_edit", json.dumps(spec)],
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": search, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    after = _digests(package)
    assert {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)} == changed


CLASSES = {
    "trajectory": {
        "axes": ["valid_time", "horizontal"],
        "extent": SPAN,
        "extension": {"storm_id": "AL092017"},
        "format": "zarr",
    },
    "ensemble_grid": {
        "axes": ["realization", "valid_time", "horizontal"],
        "extent": {"realization": ["m01", "m02"], **SPAN},
    },
    "forecast_grid": {
        "axes": ["forecast_reference_time", "valid_time", "horizontal"],
        "extent": {"forecast_reference_time": ["2025-12-31T00:00Z", "2025-12-31T06:00Z"], **SPAN},
    },
    "tidal_grid": {
        "axes": ["tide_phase", "valid_time", "horizontal"],
        "extent": {"tide_phase": ["ebb", "flood"], **SPAN},
        "axis_roles": {"tide_phase": {"standard_name": None, "extent_kind": "labels", "relation": "exact"}},
    },
}


def _add_class(root: Path, name: str) -> None:
    """Declare the class `name`, with any field and axis role it needs, in the profile alone."""
    case = CLASSES[name]
    extension = case.get("extension", {})

    def declare(profile: dict[str, Any]) -> None:
        major, minor = profile["version"].split(".")
        profile["version"] = f"{major}.{int(minor) + 1}"
        for field in extension:
            profile["fields"][field] = {
                "text": "an entry of a test",
                "group": "extension",
                "determinism": "deterministic",
                "subsumption": "exact",
            }
        profile["axis_roles"].update(case.get("axis_roles", {}))
        profile["classes"][name] = {
            "text": "an entry of a test",
            "geometry": name,
            "axes": case["axes"],
            "extension_fields": list(extension),
            "physical": dict(profile["classes"]["grid"]["physical"]),
        }

    _add_without_edit(
        root,
        lambda package: _edit_yaml(package / PROFILE, declare),
        {PROFILE},
        product_class=name,
        format=case.get("format", "netcdf"),
        extent=case["extent"],
        extension=extension,
    )


def _result_entry(package: Path, decision: str, module: str) -> dict[str, Any]:
    """Return a result option entry made from the decision's first supported option."""
    document = yaml.safe_load((package / OPTIONS).read_text(encoding="utf-8"))
    options = document["decisions"][decision]["options"]
    first = next(entry for entry in options.values() if entry["state"] == "supported")
    entry: dict[str, Any] = {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "result",
        "value_version": "1",
        "implementation": f"hydro_fetch.{module}:option",
        "roles": dict(first["roles"]),
        "kinds": [dict(row) for row in first["kinds"]],
    }
    if "vertical_datum" in first:
        entry["vertical_datum"] = first["vertical_datum"]
    if "settings" in first:
        entry["settings"] = dict(first["settings"])
    return entry


def _add_option(root: Path, decision: str, path: OptionPath | ResultPath) -> None:
    """Add a made-up option to `decision`: one registry entry and one new module."""

    def add(package: Path) -> None:
        (package / NEW_MODULE).write_text(path.module_source, encoding="utf-8")
        module = Path(NEW_MODULE).stem
        entry = _result_entry(package, decision, module) if isinstance(path, ResultPath) else _option_entry(module)
        _edit_yaml(package / OPTIONS, lambda doc: doc["decisions"][decision]["options"].update(made_up=entry))

    _add_without_edit(root, add, {OPTIONS, NEW_MODULE}, decision=decision, selection="made_up")


def _check_registered_decisions(tmp_path: Path, decisions: list[str]) -> None:
    for decision in decisions:
        assert decision in PATHS, f"decision {decision!r} has no public path in tests/product/option_paths.py"
        _add_option(_copy_package(tmp_path / decision), decision, PATHS[decision])


@pytest.mark.parametrize("name", CLASSES)
def test_a_class_is_added_by_its_profile_entries(tmp_path, name):
    _add_class(_copy_package(tmp_path), name)


def test_a_dataset_is_added_by_its_registry_entry(tmp_path):
    def add(package: Path) -> None:
        _edit_yaml(package / OPTIONS, lambda doc: doc["datasets"].update(made_up=_dataset_entry()))

    _add_without_edit(_copy_package(tmp_path), add, {OPTIONS}, dataset="made_up")


def test_a_second_option_is_added_by_its_entry_and_module(tmp_path):
    root = _copy_package(tmp_path)
    (root / "hydro_fetch" / "made_up_first.py").write_text(TEST_PATH.module_source, encoding="utf-8")
    first = {
        "text": "an entry of a test",
        "owner": "test",
        "policy": "selection_required",
        "options": {"first": _option_entry("made_up_first")},
    }
    _edit_yaml(root / "hydro_fetch" / OPTIONS, lambda doc: doc["decisions"].update({TEST_DECISION: first}))

    _add_option(root, TEST_DECISION, TEST_PATH)


def test_every_registered_decision_takes_a_new_option(tmp_path, capsys):
    decisions = list(yaml.safe_load((PACKAGE / OPTIONS).read_text(encoding="utf-8"))["decisions"])
    with capsys.disabled():
        print(f"\n{len(decisions)} registered decisions")

    _check_registered_decisions(tmp_path, decisions)


def test_a_registered_decision_without_a_public_path_fails(tmp_path):
    with pytest.raises(AssertionError, match="no public path"):
        _check_registered_decisions(tmp_path, ["unlisted_decision"])


def test_control_a_class_name_tested_in_emit_fails_the_class_case(tmp_path):
    root = _copy_package(tmp_path)
    emit_module = root / "hydro_fetch" / "product" / "emit.py"
    text = emit_module.read_text(encoding="utf-8")
    anchor = "    profile = load_profile()\n    path = Path(artifact.path)\n"
    assert text.count(anchor) == 1
    guard = (
        '    if artifact.product_class not in ("grid", "time_series"):\n'
        '        raise EmitError("emit names the class")\n'
    )
    emit_module.write_text(text.replace(anchor, guard + anchor), encoding="utf-8")

    with pytest.raises(AssertionError, match="emit names the class"):
        _add_class(root, "trajectory")


if __name__ == "__main__":
    _child(json.loads(sys.argv[1]))
