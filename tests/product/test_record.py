import json
from pathlib import Path

import pytest
from pyld import jsonld
from rocrate.rocrate import ROCrate

from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import (
    ROCRATE_CONTEXT,
    ParentRecord,
    RecordError,
    Retrieval,
    build_record,
    lasting_digest,
    with_volatile,
)

CONTEXT_FILE = Path(__file__).with_name("data") / "ro-crate-1.2-context.jsonld"

FIELDS = {
    name: canonical_json(value)
    for name, value in {
        "source_list": [{"key": "a", "dataset": "gauges"}],
        "step_list": [],
        "requested_span": {"valid_time": ["2020-01-01", "2020-01-03"]},
        "retrieved_span": {"valid_time": ["2020-01-01", "2020-01-02"]},
        "code_identity": "abc123",
        "config_identity": "def456",
        "value_versions": {"options": [], "shared": {"labels": ["1"]}},
        "source_files": [],
        "lost_days": [],
        "product_class": "grid",
        "units": "mm",
    }.items()
}
VOLATILE = {
    name: f"volatile-{name}-value" for name, field in load_profile().fields.items() if field.determinism == "volatile"
}
RETRIEVAL = Retrieval(
    "https://example.org/unit.grib",
    "2020-01-05T00:00:00Z",
    10,
    "0" * 64,
    "gauges",
    "unit.grib",
    ("2020-01-01", "2020-01-01"),
    "coverage of the gauges",
    "mark-1",
)


def _record(name="a.nc", inputs=(RETRIEVAL,), volatile=VOLATILE):
    return build_record(name, fields=FIELDS, inputs=inputs, volatile=volatile)


def _chain():
    first = _record("first.nc")
    parent = ParentRecord(Path("first.nc"), "1" * 64, json.loads(first.sidecar()))
    orphan = ParentRecord(Path("/data/orphan.nc"), "2" * 64)
    return _record("second.nc", inputs=(parent, orphan))


def test_serializes_to_identical_bytes_in_any_input_order():
    orphan = ParentRecord(Path("/data/orphan.nc"), "2" * 64)
    one, two = (_record(inputs=(RETRIEVAL, orphan)), _record(inputs=(orphan, RETRIEVAL)))
    assert one.in_band().encode() == two.in_band().encode()
    assert one.sidecar().encode() == two.sidecar().encode()


def test_no_volatile_field_or_value_is_in_band_even_from_a_parent_sidecar():
    record = _chain()
    in_band = record.in_band()
    sidecar = record.sidecar()
    for name, value in VOLATILE.items():
        assert value not in in_band and f'"{name}"' not in in_band
        assert value in sidecar
    for term in ("startTime", "endTime", "agent", "datePublished", "dateModified"):
        assert f'"{term}"' not in in_band


def test_chain_is_incomplete_when_a_parent_has_no_record():
    record = _chain()
    assert record.fields["chain_complete"] == "false"
    assert "/data/orphan.nc" in record.in_band()
    assert _record().fields["chain_complete"] == "true"


@pytest.mark.parametrize(
    "change",
    [
        {"fields": {k: v for k, v in FIELDS.items() if k != "step_list"}},
        {"fields": {**FIELDS, "host": '"h"'}},
        {"volatile": {"units": "mm"}},
        {"inputs": ()},
    ],
)
def test_record_refuses_a_bad_request(change):
    arguments = {"fields": FIELDS, "inputs": (RETRIEVAL,), **change}
    with pytest.raises(RecordError):
        build_record("a.nc", **arguments)


def test_rocrate_loads_an_emitted_sidecar(tmp_path):
    sidecar = tmp_path / "second.nc.provenance.json"
    sidecar.write_text(_chain().sidecar(), encoding="utf-8")
    (tmp_path / "second.nc").write_bytes(b"")
    (tmp_path / "ro-crate-metadata.json").write_bytes(sidecar.read_bytes())
    crate = ROCrate(tmp_path)
    assert crate.root_dataset["chain_complete"] == "false"
    assert crate.dereference("second.nc") is not None
    assert [entity["name"] for entity in crate.dereference("#action")["object"]]


def _loader(url, options=None):
    assert url == ROCRATE_CONTEXT
    return {
        "contentType": "application/ld+json",
        "contextUrl": None,
        "documentUrl": url,
        "document": json.loads(CONTEXT_FILE.read_text(encoding="utf-8")),
    }


@pytest.mark.parametrize("surface", ["sidecar", "in_band"])
def test_jsonld_expand_and_compact_drops_no_term(surface):
    document = json.loads(getattr(_chain(), surface)())
    options = {"documentLoader": _loader, "base": "arcp://uuid,0/"}
    compacted = jsonld.compact(jsonld.expand(document, options), document["@context"], options)
    after = {entity["@id"]: set(entity) for entity in compacted["@graph"]}
    for entity in document["@graph"]:
        assert set(entity) <= after[entity["@id"]], entity["@id"]


def test_lasting_digest_ignores_what_a_run_writes_later_and_sees_every_other_change(tmp_path):
    record = _record(volatile={})
    sidecar = tmp_path / "a.nc.provenance.json"
    sidecar.write_text(record.sidecar(), encoding="utf-8")
    first = lasting_digest(sidecar)

    later = with_volatile(json.loads(record.sidecar()), VOLATILE)
    sidecar.write_text(json.dumps(later, indent=2), encoding="utf-8")
    assert lasting_digest(sidecar) == first

    changed = json.loads(record.sidecar())
    next(entity for entity in changed["@graph"] if entity["@id"] == "./")["units"] = canonical_json("m")
    sidecar.write_text(canonical_json(changed), encoding="utf-8")
    assert lasting_digest(sidecar) != first
