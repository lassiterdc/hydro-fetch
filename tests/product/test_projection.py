import json

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.container import write_netcdf, write_zarr
from hydro_fetch.product.projection import ProjectionError, read_parent
from hydro_fetch.product.record import PROFILE_URI, Retrieval, build_record

FIELDS = {
    name: canonical_json(name)
    for name in (
        "source_list",
        "step_list",
        "requested_span",
        "retrieved_span",
        "code_identity",
        "config_identity",
        "value_versions",
        "lost_days",
        "product_class",
    )
}
DATA = xr.Dataset({"rain": ("t", np.arange(3.0))})


def _emit(path, inputs, writer=write_netcdf, sidecar=True, embed=True):
    record = build_record(path.name, fields=FIELDS, inputs=inputs, volatile={"host": "node1"})
    if embed:
        writer(DATA, path, fields=record.fields, record=record.in_band())
    else:
        DATA.to_netcdf(path)
    if sidecar:
        path.with_name(path.name + ".provenance.json").write_text(record.sidecar(), encoding="utf-8")
    return record


RETRIEVAL = Retrieval(
    "https://example.org/unit",
    "2020-01-05T00:00:00Z",
    10,
    "0" * 64,
    "gauges",
    "unit.grib",
    ("2020-01-01", "2020-01-01"),
    "coverage of the gauges",
    "mark-1",
)


@pytest.mark.parametrize(("name", "writer"), [("a.nc", write_netcdf), ("a.zarr", write_zarr)])
def test_sidecar_and_in_band_copy_give_the_same_child_record(tmp_path, name, writer):
    path = tmp_path / name
    _emit(path, (RETRIEVAL,), writer)
    with_sidecar = build_record("b.nc", fields=FIELDS, inputs=(read_parent(path),))
    path.with_name(name + ".provenance.json").unlink()
    in_band = build_record("b.nc", fields=FIELDS, inputs=(read_parent(path),))
    assert in_band.in_band() == with_sidecar.in_band()
    assert in_band.fields["chain_complete"] == "true"
    assert "https://example.org/unit" not in in_band.in_band()


def test_three_hops_reach_the_retrieval_and_keep_each_digest(tmp_path):
    _emit(tmp_path / "a.nc", (RETRIEVAL,))
    first = read_parent(tmp_path / "a.nc")
    _emit(tmp_path / "b.nc", (first,))
    second = read_parent(tmp_path / "b.nc")
    last = build_record("c.nc", fields=FIELDS, inputs=(second,))
    graph = {entity["@id"]: entity for entity in last.document["@graph"]}

    node, digests = graph["#action"], []
    while True:
        entity = graph[node["object"][0]["@id"]]
        if "url" in entity:
            break
        digests.append(entity["sha256"])
        if "isBasedOn" not in entity:
            break
        node = {"object": entity["isBasedOn"]}
    # The chain ends at the product retrieved from the source, named with its digests.
    assert digests == [second.digest, first.digest]
    assert entity["recordSha256"] == first.reduced().record_sha256


def test_a_parent_without_a_record_is_named_and_breaks_the_chain(tmp_path):
    path = tmp_path / "bare.nc"
    DATA.to_netcdf(path)
    parent = read_parent(path)
    assert parent.document is None
    child = build_record("b.nc", fields=FIELDS, inputs=(parent,))
    assert child.fields["chain_complete"] == "false"
    assert str(path) in child.in_band()


def test_an_incomplete_parent_leaves_the_child_incomplete(tmp_path):
    DATA.to_netcdf(tmp_path / "bare.nc")
    _emit(tmp_path / "b.nc", (read_parent(tmp_path / "bare.nc"),))
    child = build_record("c.nc", fields=FIELDS, inputs=(read_parent(tmp_path / "b.nc"),))
    assert child.fields["chain_complete"] == "false"


@pytest.mark.parametrize(("version", "readable"), [("4.7", True), ("3.1", False), ("5.0", False), ("", False)])
def test_only_a_record_of_the_same_major_version_is_read(tmp_path, version, readable):
    path = tmp_path / "a.nc"
    _emit(path, (RETRIEVAL,))
    sidecar = tmp_path / "a.nc.provenance.json"
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    for entity in document["@graph"]:
        if entity["@id"].startswith(PROFILE_URI):
            entity["version"] = version
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    if readable:
        assert read_parent(path).chain_complete
    else:
        with pytest.raises(ProjectionError) as refused:
            read_parent(path)
        assert version in str(refused.value) and "4.0" in str(refused.value)


def test_a_corrupt_sidecar_is_refused_rather_than_skipped(tmp_path):
    path = tmp_path / "a.nc"
    _emit(path, (RETRIEVAL,))
    (tmp_path / "a.nc.provenance.json").write_text("{", encoding="utf-8")
    with pytest.raises(ProjectionError):
        read_parent(path)
