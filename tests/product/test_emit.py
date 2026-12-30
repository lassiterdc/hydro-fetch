"""The emit seam: the chain back to retrieval, the refusals and the paired rename."""

from __future__ import annotations

import json
import os

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.container import payload_digest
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
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval

REGISTRY = """
decisions:
  estimator:
    owner: correction
    policy: selection_required
    options:
      ratio:
        state: supported
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
      quantile: {state: enabled_future}
datasets:
  gauges:
    state: supported
    quantities:
      rain: {kind: rate, time: period, closing_file: same_day}
    classes: [grid]
    axes: [valid_time]
    arose: observed
"""
SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
RUN = RunContext("abc123", "def456", {"host": "node-1"})
RETRIEVAL = Retrieval("https://example.org/unit.grib", "2026-02-02T00:00:00Z", 10, "0" * 64)
PHYSICAL = {"units": "mm", "timestep": "PT1H", "timezone": "UTC", "crs": "EPSG:4326"}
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
    return FromRequest(SourceEntry(dataset, "1", "observed"), RETRIEVAL, steps)


def graph(path):
    text = path.with_name(path.name + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    return {entity["@id"]: entity for entity in json.loads(text)["@graph"]}


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_chain_reaches_the_retrieval_from_the_last_artifact_alone(tmp_path, format):
    first = emit(artifact(tmp_path / "a", format), origin=request(), run_context=RUN)
    second = emit(
        artifact(tmp_path / "b", format, value=2.0, physical={}),
        origin=FromParents([ParentArtifact(first)], [STEP]),
        run_context=RUN,
    )
    digests = {path.name: payload_digest(path) for path in (first, second)}
    third = emit(
        artifact(tmp_path / "c", format, value=3.0, physical={}),
        origin=FromParents([ParentArtifact(second)]),
        run_context=RUN,
    )
    for path in (first, second):
        path.rename(tmp_path / f"gone-{path.name}")

    entities = graph(third)
    assert [e["url"] for e in entities.values() if "url" in e] == [RETRIEVAL.uri]
    assert {e["name"]: e["sha256"] for i, e in entities.items() if i.startswith("#input-")} == digests
    assert json.loads(entities[ROOT_ID]["chain_complete"]) is True
    assert json.loads(entities[ROOT_ID]["units"]) == "mm"
    identity = reconstruct_identity(third)
    assert [s.dataset for s in identity.sources] == ["gauges"]
    assert [s.option for s in identity.steps] == ["ratio"]
    assert entities[third.name + ("/" if format == "zarr" else "")]["name"] == third.name


def test_chain_is_marked_incomplete_for_a_parent_without_a_record(tmp_path):
    orphan = tmp_path / "orphan.nc"
    xr.Dataset({"rain": ("x", np.ones(3))}).to_netcdf(orphan)
    out = emit(artifact(tmp_path / "out.nc"), origin=FromParents([ParentArtifact(orphan)], [STEP]), run_context=RUN)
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
    assert [p.name for p in tmp_path.iterdir()] == ["a" + SIDECAR_SUFFIX]
