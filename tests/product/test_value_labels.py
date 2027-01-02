"""The current label of each option a product uses and of the code all products share."""

from __future__ import annotations

from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.product import options
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import (
    KINDS,
    LIBRARIES,
    OptionRefused,
    RegistryError,
    ValueVersionWarning,
    current_value_versions,
    load_registry,
    resolve,
)

SHIPPED = Path(__file__).resolve().parents[2] / "src" / "hydro_fetch" / "product" / "options.yaml"

REGISTRY = """
decisions:
  estimator:
    text: an entry of a test
    owner: correction
    policy: selection_required
    options:
      ratio:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "ratio-1"
        implementation: json:dumps
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 1}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
      fill:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "fill-1"
        implementation: json:loads
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: level, time: instant}}
            gives: {kind: level, time: instant}
        datum_from: input
      unused:
        text: an entry of a test
        state: enabled_future
  resample:
    text: an entry of a test
    owner: resampling
    policy: selection_required
    options:
      ratio:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "resample-ratio-1"
        implementation: json:dumps
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
datasets: {}
shared:
  value_version: "shared-1"
  libraries:
    numpy: ["1.0"]
    xarray: ["1.0"]
    zarr: ["1.0"]
    netcdf4: ["1.0"]
    shapely: ["1.0"]
    rioxarray: ["1.0"]
    rasterio: ["1.0"]
    pandas: ["1.0"]
    pint: ["1.0"]
    geopandas: ["1.0"]
    eccodes: ["1.0"]
    eccodeslib: ["1.0"]
    pyproj: ["1.0"]
units:
  rate: mm/h
  amount: mm
  level: m
"""


def _document() -> dict[str, Any]:
    return yaml.safe_load(REGISTRY)


def _load(tmp_path: Path, change: Callable[[dict[str, Any]], None] | None = None) -> Any:
    document = _document()
    if change is not None:
        change(document)
    path = tmp_path / "options.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return load_registry(path)


def _refused(tmp_path: Path, change: Callable[[dict[str, Any]], None], match: str) -> None:
    path = tmp_path / "options.yaml"
    document = _document()
    change(document)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    with pytest.raises(RegistryError, match=match):
        load_registry(path)


@pytest.fixture
def registry(tmp_path):
    return _load(tmp_path)


@pytest.fixture(autouse=True)
def running_libraries(monkeypatch):
    """Hold every library at the version the made-up registry lists."""
    monkeypatch.setattr(options.metadata, "version", lambda _name: "1.0")


def test_current_value_versions_gives_each_label_and_the_shared_label(registry):
    steps = [
        resolve("estimator", "ratio", registry=registry),
        resolve("estimator", "fill", registry=registry),
    ]
    assert current_value_versions(steps, registry=registry) == {
        "options": [
            {"decision": "estimator", "option": "fill", "labels": ["fill-1"]},
            {"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]},
        ],
        "shared": {"labels": ["shared-1"]},
    }


def test_an_option_of_two_decisions_with_one_name_keeps_separate_labels(registry):
    steps = [
        resolve("estimator", "ratio", registry=registry),
        resolve("resample", "ratio", registry=registry),
    ]
    assert current_value_versions(steps, registry=registry)["options"] == [
        {"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]},
        {"decision": "resample", "option": "ratio", "labels": ["resample-ratio-1"]},
    ]


def test_an_option_used_twice_is_recorded_once(registry):
    step = resolve("estimator", "ratio", registry=registry)
    assert current_value_versions([step, step], registry=registry)["options"] == [
        {"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]}
    ]


def test_an_option_that_was_not_used_is_not_in_the_record(registry):
    step = resolve("estimator", "ratio", registry=registry)
    recorded = current_value_versions([step], registry=registry)
    assert [entry["option"] for entry in recorded["options"]] == ["ratio"]


def test_retrieved_data_without_steps_records_only_the_shared_label(registry):
    assert current_value_versions([], registry=registry) == {
        "options": [],
        "shared": {"labels": ["shared-1"]},
    }


def test_an_unlisted_library_version_makes_the_shared_label_missing_with_a_warning(registry, monkeypatch):
    def version(name: str) -> str:
        return "9.9" if name == "numpy" else "1.0"

    monkeypatch.setattr(options.metadata, "version", version)
    steps = [resolve("estimator", "ratio", registry=registry)]
    with pytest.warns(ValueVersionWarning, match="numpy"):
        recorded = current_value_versions(steps, registry=registry)
    assert recorded["shared"] == {"labels": [None]}
    assert recorded["options"] == [{"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]}]


def test_a_library_that_is_not_installed_is_not_checked(registry, monkeypatch):
    def version(name: str) -> str:
        if name == "numpy":
            raise metadata.PackageNotFoundError(name)
        return "1.0"

    monkeypatch.setattr(options.metadata, "version", version)
    recorded = current_value_versions([], registry=registry)
    assert recorded["shared"] == {"labels": ["shared-1"]}


@pytest.mark.parametrize(
    ("decision", "option"),
    [("estimator", "unused"), ("estimator", "missing"), ("unheard_of", "ratio")],
    ids=["unsupported", "unregistered", "unknown_decision"],
)
def test_a_step_without_a_supported_option_is_refused(registry, decision, option):
    with pytest.raises(OptionRefused):
        current_value_versions([MethodStep(decision, option)], registry=registry)


def test_a_supported_option_without_a_value_version_is_refused(tmp_path):
    def change(doc: dict[str, Any]) -> None:
        del doc["decisions"]["estimator"]["options"]["ratio"]["value_version"]

    _refused(tmp_path, change, r"decisions\.estimator\.options\.ratio: missing value_version")


def test_a_supported_result_option_without_a_value_version_is_refused(tmp_path):
    def change(doc: dict[str, Any]) -> None:
        doc["decisions"]["estimator"]["options"]["score"] = {
            "text": "an entry of a test",
            "state": "supported",
            "gives": "result",
            "implementation": "json:dumps",
            "roles": {"input": "one"},
            "kinds": [{"accepts": {"input": {"kind": "amount", "time": "period"}}}],
            "vertical_datum": "accepted",
        }

    _refused(tmp_path, change, r"decisions\.estimator\.options\.score: missing value_version")


def test_a_registry_without_a_shared_entry_is_refused(tmp_path):
    _refused(tmp_path, lambda doc: doc.pop("shared"), r"registry: missing shared")


def test_shared_without_a_library_is_refused(tmp_path):
    def change(doc: dict[str, Any]) -> None:
        del doc["shared"]["libraries"]["numpy"]

    _refused(tmp_path, change, r"registry\.shared\.libraries: missing numpy")


def test_shared_with_an_unknown_library_is_refused(tmp_path):
    def change(doc: dict[str, Any]) -> None:
        doc["shared"]["libraries"]["numba"] = ["0.1"]

    _refused(tmp_path, change, r"registry\.shared\.libraries: unknown library\(ies\) numba")


def test_shared_with_a_library_and_no_version_is_refused(tmp_path):
    def change(doc: dict[str, Any]) -> None:
        doc["shared"]["libraries"]["pandas"] = []

    _refused(tmp_path, change, r"registry\.shared\.libraries: pandas")


def test_units_missing_a_kind_are_refused(tmp_path):
    _refused(tmp_path, lambda doc: doc["units"].pop("level"), r"registry\.units: missing level")


def test_an_unknown_kind_of_unit_is_refused(tmp_path):
    def change(doc: dict[str, Any]) -> None:
        doc["units"]["drizzle"] = "mm"

    _refused(tmp_path, change, r"registry\.units: unknown key\(s\) drizzle")


def test_the_shipped_shared_entry_holds_the_versions_of_every_library():
    shipped = load_registry(SHIPPED)
    assert set(shipped.shared.libraries) == set(LIBRARIES)
    for name, versions in shipped.shared.libraries.items():
        assert versions, name
        assert all(isinstance(version, str) and version for version in versions), name
    assert shipped.shared.value_version == "1"
    assert dict(shipped.units) == {"rate": "mm/h", "amount": "mm", "level": "m"}
    assert set(shipped.units) == set(KINDS)
