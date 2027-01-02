"""The origin of a product from retrieval records opened from disk, and every refusal."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromRequest,
    RunContext,
    emit,
    origin_from_records,
)
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval, Selection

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
SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
RUN = RunContext("abc123", "def456", {"host": "node-1"})
PHYSICAL = {
    "units": "mm/h",
    "quantity_kind": "rate",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}
SOURCE = SourceEntry("gauges", "1", "observed")


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def file_obj(name: str = "unit.grib", digest: str = "0" * 64, mark: str | None = "mark-1", **overrides):
    values = {
        "name": name,
        "address": f"https://example.org/{name}",
        "retrieved_at": "2026-02-02T00:00:00Z",
        "length": 10,
        "sha256": digest,
        "mark": mark,
        "days": ["2026-01-01"],
        "area": "coverage of the gauges",
        "path": f"files/{digest[:2]}/{digest}-{name}",
        "change": None,
    }
    values.update(overrides)
    return values


def record_obj(archive: str = "gauges", unit: str = "u1", claim: int = 1, files=None, **overrides):
    values = {
        "schema": 1,
        "kind": "retrieval",
        "archive": archive,
        "unit": unit,
        "claim": claim,
        "run": "run-1",
        "job": "j1",
        "kept": True,
        "previous": None,
        "files": [file_obj()] if files is None else files,
    }
    values.update(overrides)
    return values


def artifact(path, format="netcdf", value=1.0):
    data = xr.Dataset({"rain": ("x", np.full(3, value, dtype="float32"))})
    return Artifact(data, path, "grid", format, SPAN, SPAN, ["rain"], physical=PHYSICAL)


def root_of(path: Path) -> dict:
    text = path.with_name(path.name + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    return next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)


def test_the_record_bytes_equal_one_written_in_one_process(tmp_path):
    record = record_obj()
    retrieval = Retrieval(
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
    from_records = origin_from_records([Selection(record, ["unit.grib"])], source=SOURCE, lost_days={})
    assert isinstance(from_records, FromRequest)
    assert list(from_records.retrievals) == [retrieval]

    left = emit(artifact(tmp_path / "left" / "product.nc"), origin=from_records, run_context=RUN)
    right = emit(
        artifact(tmp_path / "right" / "product.nc"),
        origin=FromRequest(SOURCE, [retrieval], (), {}),
        run_context=RUN,
    )
    assert (left.with_name(left.name + SIDECAR_SUFFIX)).read_bytes() == (
        right.with_name(right.name + SIDECAR_SUFFIX)
    ).read_bytes()
    root = root_of(left)
    assert json.loads(root["source_files"]) == [
        {
            "dataset": "gauges",
            "days": ["2026-01-01", "2026-01-01"],
            "area": "coverage of the gauges",
            "files": [{"name": "unit.grib", "mark": "mark-1"}],
        }
    ]


def test_a_product_rests_on_files_of_several_records_in_any_order(tmp_path):
    first = record_obj(unit="20260101", files=[file_obj("a.grib", "a" * 64), file_obj("b.grib", "b" * 64)])
    second = record_obj(
        unit="20260102", claim=2, files=[file_obj("c.grib", "c" * 64, days=["2026-01-01", "2026-01-02"])]
    )
    selections = [Selection(first, ["a.grib", "b.grib"]), Selection(second, ["c.grib"])]
    forward = origin_from_records(selections, source=SOURCE, lost_days={})
    backward = origin_from_records(list(reversed(selections)), source=SOURCE, lost_days={})
    assert len(forward.retrievals) == 3 and len(backward.retrievals) == 3
    left = emit(artifact(tmp_path / "left" / "product.nc"), origin=forward, run_context=RUN)
    right = emit(artifact(tmp_path / "right" / "product.nc"), origin=backward, run_context=RUN)
    assert (left.with_name(left.name + SIDECAR_SUFFIX)).read_bytes() == (
        right.with_name(right.name + SIDECAR_SUFFIX)
    ).read_bytes()
    groups = json.loads(root_of(left)["source_files"])
    assert {entry["name"] for group in groups for entry in group["files"]} == {"a.grib", "b.grib", "c.grib"}


def test_selecting_one_of_two_records_that_hold_a_name_keeps_only_its_digest_and_mark(tmp_path):
    one = record_obj(unit="u1", claim=1, files=[file_obj("unit.grib", "1" * 64, mark="mark-a")])
    two = record_obj(unit="u2", claim=2, files=[file_obj("unit.grib", "2" * 64, mark="mark-b")])
    for left_record, right_record in ((one, two), (two, one)):
        origin = origin_from_records(
            [Selection(left_record, ["unit.grib"]), Selection(right_record, ["unit.grib"])],
            source=SOURCE,
            lost_days={},
        )
        assert sorted((item.sha256, item.mark) for item in origin.retrievals) == [
            ("1" * 64, "mark-a"),
            ("2" * 64, "mark-b"),
        ]
        out = emit(artifact(tmp_path / f"out-{left_record['claim']}" / "product.nc"), origin=origin, run_context=RUN)
        entities = json.loads((out.with_name(out.name + SIDECAR_SUFFIX)).read_text(encoding="utf-8"))["@graph"]
        digests = {entity["sha256"] for entity in entities if entity.get("name") == "unit.grib" and "sha256" in entity}
        assert {"1" * 64, "2" * 64} <= digests


def test_a_selection_accepts_a_mapping_or_a_pair_as_its_content(tmp_path):
    record = record_obj(files=[file_obj("a.grib", "a" * 64), file_obj("b.grib", "b" * 64)])
    mapping = origin_from_records([{"record": record, "files": ["a.grib"]}], source=SOURCE, lost_days={})
    pair = origin_from_records([(record, ["a.grib"])], source=SOURCE, lost_days={})
    assert mapping == pair
    assert [item.name for item in mapping.retrievals] == ["a.grib"]


def test_consecutive_days_form_one_run_and_a_gap_starts_another(tmp_path):
    origin = origin_from_records(
        [
            Selection(
                record_obj(files=[file_obj("a.grib", days=["2026-01-02", "2026-01-01", "2026-01-03"])]), ["a.grib"]
            )
        ],
        source=SOURCE,
        lost_days={},
    )
    assert origin.retrievals[0].days == ("2026-01-01", "2026-01-03")

    gapped = record_obj(files=[file_obj("a.grib", days=["2026-01-03", "2026-01-01"])])
    origin = origin_from_records([Selection(gapped, ["a.grib"])], source=SOURCE, lost_days={})
    runs = ("2026-01-01", "2026-01-01", "2026-01-03", "2026-01-03")
    assert origin.retrievals[0].days == runs
    path = emit(artifact(tmp_path / "a.nc"), origin=origin, run_context=RUN)
    assert json.loads(root_of(path)["source_files"])[0]["days"] == list(runs)


@pytest.mark.parametrize(
    ("overrides", "selection_overrides", "needle"),
    [
        ({"schema": 2}, {}, "unknown form"),
        ({"kind": "withdrawal"}, {}, "unknown form"),
        ({"unit": None}, {}, "missing fact 'unit'"),
        ({"claim": 0}, {}, "claim"),
        ({"files": [file_obj(sha256=None)]}, {}, "'sha256'"),
        ({"files": [file_obj(name="other.grib")]}, {}, "holds no file named 'unit.grib'"),
        ({"files": [file_obj(), file_obj(digest="1" * 64)]}, {}, "twice"),
        ({"files": [file_obj(area="")]}, {}, "'area'"),
        ({"files": [file_obj(days=[])]}, {}, "days"),
    ],
)
def test_every_refusal_names_the_record_the_file_or_fact_and_the_archive_unit_claim(
    tmp_path, overrides, selection_overrides, needle
):
    record = record_obj(**overrides)
    for key in [key for key, value in overrides.items() if value is None]:
        record.pop(key)
    files = selection_overrides.get("files", ["unit.grib"])
    with pytest.raises(EmitError) as refused:
        origin_from_records([Selection(record, files)], source=SOURCE, lost_days={})
    message = str(refused.value)
    assert needle in message
    assert "gauges" in message and "claim" in message
    if "unit" in record:
        assert "u1" in message


def test_refusals_of_the_selection_itself_are_named(tmp_path):
    record = record_obj(files=[file_obj("a.grib"), file_obj("b.grib")])
    with pytest.raises(EmitError, match="chosen twice"):
        origin_from_records([Selection(record, ["a.grib", "a.grib"])], source=SOURCE, lost_days={})
    with pytest.raises(EmitError, match="chooses no file"):
        origin_from_records([], source=SOURCE, lost_days={})
    with pytest.raises(EmitError, match="lost_days"):
        origin_from_records([Selection(record, ["a.grib"])], source=SOURCE)
    with pytest.raises(EmitError, match="selections"):
        origin_from_records(Selection(record, ["a.grib"]), source=SOURCE, lost_days={})


def test_a_lost_days_refusal_leaves_no_product(tmp_path):
    origin = origin_from_records(
        [Selection(record_obj(), ["unit.grib"])], source=SOURCE, lost_days={"gauges": ["2026-03-09"]}
    )
    with pytest.raises(EmitError, match="2026-03-09"):
        emit(artifact(tmp_path / "a.nc"), origin=origin, run_context=RUN)
    assert not any(not entry.name.startswith(".") for entry in tmp_path.iterdir())
