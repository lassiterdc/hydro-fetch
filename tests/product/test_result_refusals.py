"""Keeping a result from being taken for a product: the refusal, the marks and the store."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product import emit as emit_module
from hydro_fetch.product import options
from hydro_fetch.product.container import open_artifact, write_netcdf
from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromParents,
    FromProducts,
    ParentArtifact,
    Result,
    emit,
)
from hydro_fetch.product.identity import IdentityError, reconstruct_identity
from hydro_fetch.product.profile import FormatEntry, load_profile
from hydro_fetch.product.projection import ProjectionError, open_file, read_parent
from hydro_fetch.product.relation import describe_store, read_store_entry, stored_files
from hydro_fetch.product.result import is_result_file, is_result_record
from tests.product.test_results import (
    AGREE,
    PHYSICAL,
    RUN,
    SPAN,
    _registry_text,
    in_band,
    product,
    write_result,
)


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(_registry_text(), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def _grid_data() -> xr.Dataset:
    return xr.Dataset({"rain": ("x", np.full(3, 1.0, dtype="float32"), {"units": "mm/h"})})


def _result_data() -> xr.Dataset:
    return xr.Dataset({"score": ("x", np.array([0.5], dtype="float64"), {"units": "1"})})


def _plain_profile():
    profile = load_profile()
    plain = FormatEntry(
        "plain",
        "sidecar_only",
        "hydro_fetch.delivery.tables:write_json",
        "hydro_fetch.delivery.tables:read_json",
        "an entry of a test",
    )
    return replace(profile, formats=MappingProxyType({**profile.formats, "plain": plain}))


def _write(output: str, target: Path, source: Path) -> Path:
    if output == "product":
        artifact: Any = Artifact(_grid_data(), target, "grid", "netcdf", SPAN, SPAN, ["rain"], physical=PHYSICAL)
        origin: Any = FromParents([ParentArtifact(source)], lost_days={})
    elif output == "delivery":
        artifact = Artifact(_grid_data(), target, "grid", "plain", SPAN, SPAN, ["rain"], physical=PHYSICAL)
        origin = FromParents([ParentArtifact(source)], lost_days={})
    else:
        artifact = Result(_result_data(), target, "netcdf", ["score"])
        origin = FromProducts({"left": [source]}, (AGREE,), [], [], {})
    return emit(artifact, origin=origin, run_context=RUN)


def _place_result(tmp_path: Path, placement: str) -> Path:
    work = tmp_path / "work"
    path = write_result(work, "r.nc")
    sidecar = path.with_name(path.name + ".provenance.json")
    if placement == "bare":
        sidecar.unlink()
    elif placement == "moved":
        moved = work / "moved.nc"
        path.rename(moved)
        sidecar.rename(work / "moved.nc.provenance.json")
        path = moved
    return path


@pytest.mark.parametrize("output", ["product", "result", "delivery"])
@pytest.mark.parametrize("placement", ["beside", "bare", "moved"])
def test_a_result_is_refused_as_an_input_of_every_file_emit_writes(tmp_path, monkeypatch, output, placement):
    if output == "delivery":
        monkeypatch.setattr(emit_module, "load_profile", lambda profile=None: _plain_profile())
    source = _place_result(tmp_path, placement)
    out = tmp_path / "out"
    out.mkdir()
    target = out / "written.nc"
    with pytest.raises(EmitError) as refused:
        _write(output, target, source)
    assert "result" in str(refused.value)
    assert not target.exists()
    assert not target.with_name(target.name + ".provenance.json").exists()
    assert list(out.iterdir()) == []


def test_asking_for_the_identity_of_a_result_is_refused_with_the_same_reason(tmp_path):
    path = write_result(tmp_path, "r.nc")
    with pytest.raises(IdentityError) as refused:
        reconstruct_identity(path)
    assert "result" in str(refused.value)


def test_a_result_is_refused_before_its_record_version_is_judged(tmp_path):
    path = write_result(tmp_path, "r.nc")
    sidecar = path.with_name(path.name + ".provenance.json")
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    document["@graph"].append(
        {
            "@id": "https://github.com/lassiterdc/hydro-fetch/result/9.0",
            "@type": ["CreativeWork", "Profile"],
            "name": "hydro-fetch result form",
            "version": "9.0",
        }
    )
    for entity in document["@graph"]:
        if entity["@id"] == "./":
            entity["conformsTo"] = {"@id": "https://github.com/lassiterdc/hydro-fetch/result/9.0"}
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ProjectionError) as refused:
        read_parent(path)
    message = str(refused.value)
    assert "result" in message and "9.0" not in message


def test_the_mark_of_a_result_is_found_in_the_file_alone_and_in_the_record_alone(tmp_path):
    path = write_result(tmp_path, "r.nc")
    sidecar = path.with_name(path.name + ".provenance.json")
    record_text = in_band(path)
    with open_artifact(path) as data:
        assert is_result_file(data)
    assert is_result_record(json.loads(sidecar.read_text(encoding="utf-8")))

    sidecar.unlink()
    with open_file(path) as opened:
        assert opened.sort == "result"
        assert is_result_record(opened.record)
        values = opened.values.load()

    copy = tmp_path / "record_only.nc"
    write_netcdf(values, copy, fields={"conforms_to": '"other"'}, record=record_text)
    copy.with_name(copy.name + ".provenance.json").write_text(json.dumps(opened.record), encoding="utf-8")
    with open_artifact(copy) as data:
        assert not is_result_file(data)
    with open_file(copy) as other:
        assert other.sort == "result"
        assert is_result_record(other.record)


def test_read_store_entry_gives_an_entry_of_a_product_and_none_of_a_result(tmp_path):
    folder = tmp_path / "store"
    first = product(folder, "a.nc", value=1.0)
    second = product(folder, "b.nc", value=2.0)
    result_path = write_result(folder, "c.nc")

    entry = read_store_entry(first)
    assert entry is not None
    assert entry.path == str(first)
    assert entry.product_class == "grid"
    assert entry.variables == ("rain",)
    assert entry.extent == SPAN
    assert entry.identity == reconstruct_identity(first)
    assert read_store_entry(result_path) is None

    listed = stored_files(folder)
    assert listed == [first, second]
    entries = [item for path in listed if (item := read_store_entry(path)) is not None]
    description = describe_store(entries)
    assert [record.path for record in description.records] == [str(first), str(second)]
    assert description.authoritative is False
