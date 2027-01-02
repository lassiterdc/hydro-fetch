"""The emit seam: the chain back to retrieval, the refusals and the paired rename."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from importlib import import_module

import dask
import dask.array as da
import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.container import open_artifact, payload_digest
from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromParents,
    FromRequest,
    ParentArtifact,
    RunContext,
    emit,
)
from hydro_fetch.product.identity import MethodStep, SourceEntry, reconstruct_identity
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval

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
        value_version: "1"
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: rate, time: period}}
            gives: {kind: rate, time: period}
      quantile: {text: an entry of a test, state: enabled_future}
datasets:
  gauges:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: rate, time: period, closing_file: same_day}
    classes: [grid]
    axes: [valid_time]
    arose: observed
    version: "1"
    first_day: "2026-01-01"
    grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 2, ny: 2}
shared:
  value_version: "1"
  libraries:
    numpy: ["2.0"]
    xarray: ["2026.9.0"]
    zarr: ["3.1.6"]
    netcdf4: ["1.7.6"]
    shapely: ["2.2.0"]
    rioxarray: ["0.19.0"]
    rasterio: ["0.19.0"]
    pandas: ["3.1.2"]
    pint: ["0.25.3"]
    geopandas: ["1.2.1"]
    eccodes: ["2.51.0"]
    eccodeslib: ["2.50.2.38"]
    pyproj: ["3.8.0"]
units:
  rate: mm/h
  amount: mm
  level: m
"""
# `hydro_fetch.product` exports the function `emit`, which hides the module of that name.
emit_module = import_module("hydro_fetch.product.emit")
SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
RUN = RunContext("abc123", "def456", {"host": "node-1"})
RETRIEVAL = Retrieval(
    "https://example.org/unit.grib",
    "2026-02-02T00:00:00Z",
    10,
    "0" * 64,
    "gauges",
    "unit.grib",
    ("2026-01-01", "2026-01-01"),
    "coverage of the gauges",
    "mark-1",
)
PHYSICAL = {
    "units": "mm/h",
    "quantity_kind": "rate",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}
STEP = MethodStep("estimator", "ratio", produces=("rain",))


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def artifact(path, format="netcdf", product_class="grid", physical=PHYSICAL, value=1.0):
    data = xr.Dataset({"rain": ("x", np.full(3, value, dtype="float32"))})
    return Artifact(data, path, product_class, format, SPAN, SPAN, ["rain"], physical=physical)


def request(dataset="gauges", steps=()):
    return FromRequest(SourceEntry(dataset, "1", "observed"), [RETRIEVAL], steps, {})


def graph(path):
    text = path.with_name(path.name + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    return {entity["@id"]: entity for entity in json.loads(text)["@graph"]}


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_chain_reaches_the_retrieval_from_the_last_artifact_alone(tmp_path, format):
    first = emit(artifact(tmp_path / "a", format), origin=request(), run_context=RUN)
    second = emit(
        artifact(tmp_path / "b", format, value=2.0, physical={"quantity_kind": "rate"}),
        origin=FromParents([ParentArtifact(first)], [STEP], {}),
        run_context=RUN,
    )
    digests = {path.name: payload_digest(path) for path in (first, second)}
    third = emit(
        artifact(tmp_path / "c", format, value=3.0, physical={"quantity_kind": "rate"}),
        origin=FromParents([ParentArtifact(second)], lost_days={}),
        run_context=RUN,
    )
    for path in (first, second):
        path.rename(tmp_path / f"gone-{path.name}")

    entities = graph(third)
    # No address of a source file: the chain ends at the product retrieved from the source.
    assert not [e for e in entities.values() if "url" in e]
    (direct,) = entities["#action"]["object"]
    (earlier,) = entities[direct["@id"]]["isBasedOn"]
    assert entities[earlier["@id"]]["name"] == first.name and "isBasedOn" not in entities[earlier["@id"]]
    assert {e["name"]: e["sha256"] for i, e in entities.items() if i.startswith("#input-")} == digests
    assert json.loads(entities[ROOT_ID]["chain_complete"]) is True
    assert json.loads(entities[ROOT_ID]["units"]) == "mm/h"
    identity = reconstruct_identity(third)
    assert [s.dataset for s in identity.sources] == ["gauges"]
    assert [s.option for s in identity.steps] == ["ratio"]
    assert entities[third.name + ("/" if format == "zarr" else "")]["name"] == third.name


def test_chain_is_marked_incomplete_for_a_parent_without_a_record(tmp_path):
    orphan = tmp_path / "orphan.nc"
    xr.Dataset({"rain": ("x", np.ones(3))}).to_netcdf(orphan)
    out = emit(artifact(tmp_path / "out.nc"), origin=FromParents([ParentArtifact(orphan)], [STEP], {}), run_context=RUN)
    assert json.loads(graph(out)[ROOT_ID]["chain_complete"]) is False


@pytest.mark.parametrize(
    ("changes", "origin"),
    [
        ({}, request(steps=[MethodStep("estimator", "quantile", produces=("rain",))])),
        ({}, request("radar")),
        ({"product_class": "trajectory"}, request()),
        ({"format": "geojson"}, request()),
        ({"physical": {**PHYSICAL, "colour": "red"}}, request()),
        ({"physical": {"units": "mm"}}, request()),
    ],
    ids=["option", "dataset", "class", "format", "field", "missing-fact"],
)
def test_refusal_leaves_no_file(tmp_path, changes, origin):
    with pytest.raises(EmitError):
        emit(artifact(tmp_path / "a.nc", **changes), origin=origin, run_context=RUN)
    assert list(tmp_path.iterdir()) == []


def test_refuses_a_source_of_another_version_and_leaves_no_file(tmp_path):
    origin = FromRequest(SourceEntry("gauges", "2", "observed"), [RETRIEVAL], lost_days={})
    with pytest.raises(EmitError, match="version"):
        emit(artifact(tmp_path / "a.nc"), origin=origin, run_context=RUN)
    assert list(tmp_path.iterdir()) == []


def test_refuses_an_existing_target_and_leaves_it_alone(tmp_path):
    target = tmp_path / "a.nc"
    target.write_bytes(b"mine")
    with pytest.raises(EmitError):
        emit(artifact(target), origin=request(), run_context=RUN)
    assert list(tmp_path.iterdir()) == [target] and target.read_bytes() == b"mine"


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_atomic_failure_between_the_renames_leaves_a_sidecar_and_no_artifact(tmp_path, monkeypatch, format):
    replace = os.replace

    def fail_on_artifact(source, target):
        if target == tmp_path / "a":
            raise OSError("interrupted")
        replace(source, target)

    monkeypatch.setattr(os, "replace", fail_on_artifact)
    with pytest.raises(OSError, match="interrupted"):
        emit(artifact(tmp_path / "a", format), origin=request(), run_context=RUN)
    visible = [p.name for p in tmp_path.iterdir() if not p.name.startswith(".")]
    assert visible == ["a" + SIDECAR_SUFFIX]
    assert not (tmp_path / ".hydro-fetch" / "a" / "new").exists()


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
@pytest.mark.parametrize("units", ["mm/h", {"rain": "mm/h", "more": "mm/h"}], ids=["one", "per-variable"])
def test_each_numeric_variable_carries_its_stated_unit(tmp_path, format, units):
    data = xr.Dataset({"rain": ("x", np.ones(3)), "more": ("x", np.zeros(3))})
    made = Artifact(
        data, tmp_path / "a", "grid", format, SPAN, SPAN, ["rain", "more"], physical={**PHYSICAL, "units": units}
    )
    origin = FromRequest(SourceEntry("gauges", "1", "observed"), [RETRIEVAL], (), {}, {"more": "rain"})
    path = emit(made, origin=origin, run_context=RUN)

    with open_artifact(path) as written:
        assert [written[name].attrs.get("units") for name in ("rain", "more")] == ["mm/h", "mm/h"]
    assert data["rain"].attrs == {} and data["more"].attrs == {}


def test_refuses_data_whose_attribute_states_another_unit(tmp_path):
    made = artifact(tmp_path / "a.nc")
    made.data["rain"].attrs["units"] = "mm"
    with pytest.raises(EmitError, match="contradicts"):
        emit(made, origin=request(), run_context=RUN)
    assert list(tmp_path.iterdir()) == []


def test_a_product_without_a_unit_gets_no_attribute(tmp_path, monkeypatch):
    profile = load_profile()
    grid = profile.classes["grid"]
    optional = replace(grid, physical={**grid.physical, "units": "optional"})
    monkeypatch.setattr(emit_module, "load_profile", lambda: replace(profile, classes={"grid": optional}))
    physical = {name: value for name, value in PHYSICAL.items() if name != "units"}

    path = emit(artifact(tmp_path / "a.nc", physical=physical), origin=request(), run_context=RUN)

    with open_artifact(path) as written:
        assert "units" not in written["rain"].attrs


def lazy_artifact(path, format, values, worked):
    def block(index):
        worked.append(index)
        return np.full(2, values[index], dtype="float32")

    parts = [da.from_delayed(dask.delayed(block)(i), shape=(2,), dtype="float32") for i in range(len(values))]
    data = xr.Dataset({"rain": ("x", da.concatenate(parts))})
    return Artifact(data, path, "grid", format, SPAN, SPAN, ["rain"], physical=PHYSICAL)


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_value_in_the_last_block_alone_is_written_and_each_block_is_worked_out_once(tmp_path, format):
    worked = []
    made = lazy_artifact(tmp_path / "a", format, [np.nan, np.nan, 1.0], worked)
    path = emit(made, origin=request(), run_context=RUN)
    assert sorted(worked) == [0, 1, 2]
    with open_artifact(path) as written:
        np.testing.assert_array_equal(written["rain"].values, [np.nan] * 4 + [1.0, 1.0])
        assert written["rain"].attrs["units"] == "mm/h"


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_lazy_product_without_any_value_is_refused_and_leaves_nothing(tmp_path, format):
    worked = []
    with pytest.raises(EmitError, match="rain: holds no valid value"):
        emit(lazy_artifact(tmp_path / "a", format, [np.nan] * 3, worked), origin=request(), run_context=RUN)
    assert sorted(worked) == [0, 1, 2]
    # What stays is the lock of the hold; nothing is staged or published.
    assert [p.name for p in tmp_path.iterdir()] == [".hydro-fetch"]
    assert [p.name for p in (tmp_path / ".hydro-fetch" / "a").iterdir()] == ["lock"]


def missing_block():
    return np.full(2, np.nan, dtype="float32")


def present_block():
    return np.ones(2, dtype="float32")


@pytest.mark.parametrize(("block", "written"), [(present_block, True), (missing_block, False)])
def test_blocks_worked_out_in_another_process_fall_back_to_a_check(tmp_path, block, written):
    values = da.from_delayed(dask.delayed(block)(), shape=(2,), dtype="float32")
    data = xr.Dataset({"rain": ("x", values)})
    made = Artifact(data, tmp_path / "a", "grid", "zarr", SPAN, SPAN, ["rain"], physical=PHYSICAL)
    with dask.config.set(scheduler="processes"):
        if written:
            assert emit(made, origin=request(), run_context=RUN).exists()
        else:
            with pytest.raises(EmitError, match="holds no valid value"):
                emit(made, origin=request(), run_context=RUN)
