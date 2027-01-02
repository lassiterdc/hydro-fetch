"""The facts a record states: value versions, source files, the product class and the record size."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.emit import (
    Artifact,
    FromParents,
    FromRequest,
    ParentArtifact,
    RunContext,
    emit,
)
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.options import ValueVersionWarning, current_value_versions
from hydro_fetch.product.record import (
    ROOT_ID,
    SIDECAR_SUFFIX,
    ParentRecord,
    RecordError,
    Retrieval,
    build_record,
    files_checksum,
)
from hydro_fetch.product.relation import declare_relation

from . import stores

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
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
      fill:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "fill-1"
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
      ahead:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "ahead-1"
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 1}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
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
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
datasets:
  gauges:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: amount, time: period, closing_file: same_day}
      snow: {kind: amount, time: period, closing_file: same_day}
    classes: [grid]
    axes: [valid_time]
    arose: observed
    version: "1"
    first_day: "2026-01-01"
    grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 2, ny: 2}
  radar:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: amount, time: period, closing_file: same_day}
    classes: [grid]
    axes: [valid_time]
    arose: observed
    version: "1"
    first_day: "2026-01-01"
    grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 2, ny: 2}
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
SPAN = {"valid_time": ["2026-01-01T00:00:00Z", "2026-01-02T23:59:59Z"]}
RUN = RunContext("code-1", "config-1", {"host": "node-1"})
STAMPS = pd.date_range("2026-01-01 00:00", periods=3, freq="h")
PHYSICAL = {
    "units": "mm",
    "quantity_kind": "amount",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}
RATIO = MethodStep("estimator", "ratio", produces=("rain",))
FILL = MethodStep("estimator", "fill", produces=("rain",))
AHEAD = MethodStep("estimator", "ahead", produces=("rain",))
RESAMPLE_RATIO = MethodStep("resample", "ratio", produces=("rain",))


def retrieval(
    name: str = "unit.grib",
    *,
    dataset: str = "gauges",
    days: tuple[str, str] = ("2026-01-01", "2026-01-01"),
    area: str = "coverage of the gauges",
    mark: str | None = "mark-1",
    uri: str | None = None,
) -> Retrieval:
    return Retrieval(
        uri or f"https://example.org/{dataset}/{name}",
        "2026-02-02T00:00:00Z",
        10,
        "0" * 64,
        dataset,
        name,
        days,
        area,
        mark,
    )


@pytest.fixture(autouse=True)
def running_libraries(monkeypatch):
    monkeypatch.setattr(options.metadata, "version", lambda _name: "1.0")


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def relabel(tmp_path, monkeypatch, *, option: str | None = None, label: str = "2", shared: str | None = None) -> None:
    """Return a copy of the registry with one option label or the shared label changed."""
    text = REGISTRY
    if option is not None:
        text = text.replace(f'value_version: "{option}"', f'value_version: "{label}"')
    if shared is not None:
        text = text.replace('value_version: "shared-1"', f'value_version: "{shared}"')
    path = tmp_path / "relabelled.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def artifact(
    path: str | Path,
    *,
    format: str = "netcdf",
    product_class: str = "grid",
    variables: tuple[str, ...] = ("rain",),
    physical: dict[str, Any] | None = None,
    extent: dict[str, Any] | None = None,
    extension: dict[str, Any] | None = None,
) -> Artifact:
    stamps = STAMPS
    if product_class == "grid":
        data = xr.Dataset(
            {name: (("time", "y", "x"), np.ones((len(stamps), 2, 2), dtype="float32")) for name in variables},
            coords={"time": stamps, "y": [0.0, 1.0], "x": [0.0, 1.0]},
        )
    else:
        data = xr.Dataset(
            {name: (("time", "feature"), np.ones((len(stamps), 1), dtype="float64")) for name in variables},
            coords={"time": stamps, "feature": ["A"]},
        )
    span = dict(SPAN if extent is None else extent)
    return Artifact(
        data,
        Path(path),
        product_class,
        format,
        span,
        span,
        list(variables),
        physical=dict(PHYSICAL if physical is None else physical),
        extension={}
        if product_class == "grid"
        else dict(extension or {"feature_id": ["A"], "feature_authority": "NOAA CO-OPS"}),
    )


def request(
    *,
    dataset: str = "gauges",
    retrievals: tuple[Retrieval, ...] | None = None,
    steps: tuple[MethodStep, ...] = (),
    lost_days: dict[str, Any] | None = None,
) -> FromRequest:
    return FromRequest(
        SourceEntry(dataset, "1", "observed"),
        list(retrievals) if retrievals is not None else [retrieval()],
        steps,
        {} if lost_days is None else lost_days,
    )


def parents(
    *paths: str | Path, steps: tuple[MethodStep, ...] = (), lost_days: dict[str, Any] | None = None
) -> FromParents:
    return FromParents(
        [ParentArtifact(path) for path in paths],
        steps,
        {} if lost_days is None else lost_days,
    )


def fields_of(path: str | Path) -> dict[str, Any]:
    """Return the record fields read from the artifact alone, with no sidecar."""
    from hydro_fetch.product.container import FIELD_PREFIX, RECORD_NAME, open_artifact

    with open_artifact(path) as opened:
        return {
            str(name)[len(FIELD_PREFIX) :]: json.loads(opened[name].values.item())
            for name in opened.coords
            if str(name).startswith(FIELD_PREFIX) and str(name) != RECORD_NAME
        }


def sidecar_field(path: str | Path, name: str) -> Any:
    """Return the record field `name` read from the sidecar beside the artifact."""
    text = Path(str(path) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    root = next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)
    return json.loads(root[name])


def in_band_bytes(path: str | Path) -> bytes:
    """Return the in-band record text of the artifact at `path`."""
    from hydro_fetch.product.container import RECORD_NAME, open_artifact

    with open_artifact(path, decode=False) as opened:
        return opened[RECORD_NAME].values.item().encode("utf-8")


# The value versions.


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_product_reads_back_the_label_of_each_option_and_the_shared_label(tmp_path, format):
    steps = (RATIO, FILL)
    path = emit(
        artifact(tmp_path / f"a.{format}", format=format, variables=("rain", "snow")),
        origin=request(steps=steps),
        run_context=RUN,
    )
    expected = {
        "options": [
            {"decision": "estimator", "option": "fill", "labels": ["fill-1"]},
            {"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]},
        ],
        "shared": {"labels": ["shared-1"]},
    }
    assert sidecar_field(path, "value_versions") == expected
    Path(str(path) + SIDECAR_SUFFIX).unlink()
    assert fields_of(path)["value_versions"] == expected
    assert all(entry["option"] != "unused" for entry in expected["options"])


def test_retrieved_data_without_steps_records_only_the_shared_label(tmp_path):
    path = emit(artifact(tmp_path / "a.nc"), origin=request(), run_context=RUN)
    assert fields_of(path)["value_versions"] == {"options": [], "shared": {"labels": ["shared-1"]}}


def test_a_parent_keeps_its_old_option_label_and_holds_both_shared_labels(tmp_path, monkeypatch):
    parent = emit(artifact(tmp_path / "parent.nc"), origin=request(steps=(RATIO,)), run_context=RUN)
    relabel(tmp_path, monkeypatch, option="ratio-1", label="ratio-2", shared="shared-2")
    child = emit(artifact(tmp_path / "child.nc"), origin=parents(parent), run_context=RUN)
    assert fields_of(child)["value_versions"] == {
        "options": [{"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]}],
        "shared": {"labels": ["shared-1", "shared-2"]},
    }


def test_two_parents_with_one_option_differ_hold_both_labels_and_ignore_parent_order(tmp_path, monkeypatch):
    first = emit(artifact(tmp_path / "first.nc"), origin=request(steps=(RATIO,)), run_context=RUN)
    relabel(tmp_path, monkeypatch, option="ratio-1", label="ratio-2")
    second = emit(artifact(tmp_path / "second.nc"), origin=request(steps=(RATIO,)), run_context=RUN)
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    one = emit(
        artifact(tmp_path / "one" / "child.nc", physical={"quantity_kind": "amount"}),
        origin=parents(first, second),
        run_context=RUN,
    )
    other = emit(
        artifact(tmp_path / "two" / "child.nc", physical={"quantity_kind": "amount"}),
        origin=parents(second, first),
        run_context=RUN,
    )
    assert fields_of(one)["value_versions"]["options"] == [
        {"decision": "estimator", "option": "ratio", "labels": ["ratio-1", "ratio-2"]}
    ]
    assert in_band_bytes(one) == in_band_bytes(other)


def test_two_decisions_with_the_same_option_name_keep_separate_labels(tmp_path):
    path = emit(
        artifact(tmp_path / "a.nc", variables=("rain", "snow")),
        origin=request(steps=(RATIO, RESAMPLE_RATIO)),
        run_context=RUN,
    )
    assert fields_of(path)["value_versions"]["options"] == [
        {"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]},
        {"decision": "resample", "option": "ratio", "labels": ["resample-ratio-1"]},
    ]


def test_the_public_function_and_a_new_product_give_the_same_labels(tmp_path):
    steps = (RATIO, FILL)
    path = emit(
        artifact(tmp_path / "a.nc", variables=("rain", "snow")),
        origin=request(steps=steps),
        run_context=RUN,
    )
    assert fields_of(path)["value_versions"] == current_value_versions(steps)


def test_an_environment_that_is_not_listed_records_the_shared_label_as_missing(tmp_path, monkeypatch):
    def unlisted(name: str) -> str:
        return "9.9" if name == "numpy" else "1.0"

    monkeypatch.setattr(options.metadata, "version", unlisted)
    with pytest.warns(ValueVersionWarning, match="numpy"):
        expected = current_value_versions((RATIO,))
    with pytest.warns(ValueVersionWarning, match="numpy"):
        path = emit(artifact(tmp_path / "a.nc"), origin=request(steps=(RATIO,)), run_context=RUN)
    recorded = fields_of(path)["value_versions"]
    assert recorded == expected
    assert recorded["shared"] == {"labels": [None]}


def test_a_product_made_from_a_parent_without_a_record_records_a_missing_shared_label(tmp_path):
    orphan = tmp_path / "orphan.nc"
    xr.Dataset({"rain": ("x", np.ones(3))}).to_netcdf(orphan)
    child = emit(artifact(tmp_path / "child.nc"), origin=parents(orphan, steps=(RATIO,)), run_context=RUN)
    recorded = fields_of(child)["value_versions"]
    assert recorded == {
        "options": [{"decision": "estimator", "option": "ratio", "labels": ["ratio-1"]}],
        "shared": {"labels": [None, "shared-1"]},
    }
    assert fields_of(child)["chain_complete"] is False
    stored = stores.read_store(child)
    assert not stores.serves(stored, stores.Request(steps=(RATIO,)), declare_relation())


def _labels_store(value_versions: dict[str, Any]) -> stores.StoredProduct:
    base = stores.make_store(days=("2026-07-01", "2026-07-01"), absent=("2026-07-01.nc",))
    return stores.StoredProduct(
        product_class="grid",
        variables=("rain",),
        extent=base.extent,
        identity=base.identity,
        position="interval_start",
        value_versions=value_versions,
        source_files=(),
        lost_days=(),
    )


def test_the_label_reader_applies_the_rule_of_equal_labelling():
    declared = declare_relation()
    current = {"options": [], "shared": {"labels": ["shared-1"]}}
    wanted = stores.Request(days=("2026-07-01", "2026-07-01"), value_versions=current)

    def serves(recorded: dict[str, Any]) -> bool:
        return stores.serves(_labels_store(recorded), wanted, declared)

    assert serves(current)
    assert not serves({"options": [], "shared": {"labels": ["shared-1", None]}})
    assert not serves({"options": [], "shared": {"labels": [None, None]}})
    assert not serves({"options": [], "shared": {"labels": ["shared-2"]}})
    missing = {"options": [], "shared": {"labels": [None]}}
    assert not stores.serves(_labels_store(missing), stores.Request(value_versions=missing), declared)


# The source files.


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_product_made_from_three_files_reads_back_their_facts(tmp_path, format):
    files = (
        retrieval("a.grib", days=("2026-01-01", "2026-01-01"), mark="mark-a"),
        retrieval("b.grib", days=("2026-01-01", "2026-01-01"), mark=None),
        retrieval("c.grib", dataset="radar", days=("2026-01-02", "2026-01-02"), area="radar area", mark="mark-c"),
    )
    path = emit(artifact(tmp_path / f"a.{format}", format=format), origin=request(retrievals=files), run_context=RUN)
    expected = [
        {
            "dataset": "gauges",
            "days": ["2026-01-01", "2026-01-01"],
            "area": "coverage of the gauges",
            "files": [{"name": "a.grib", "mark": "mark-a"}, {"name": "b.grib", "mark": None}],
        },
        {
            "dataset": "radar",
            "days": ["2026-01-02", "2026-01-02"],
            "area": "radar area",
            "files": [{"name": "c.grib", "mark": "mark-c"}],
        },
    ]
    assert sidecar_field(path, "source_files") == expected
    Path(str(path) + SIDECAR_SUFFIX).unlink()
    assert fields_of(path)["source_files"] == expected


def test_a_derived_product_holds_the_files_of_its_parents_each_once(tmp_path):
    first = retrieval("a.grib")
    second = retrieval("b.grib")
    third = retrieval("c.grib")
    one = emit(artifact(tmp_path / "one.nc"), origin=request(retrievals=(first, second)), run_context=RUN)
    two = emit(artifact(tmp_path / "two.nc"), origin=request(retrievals=(second, third)), run_context=RUN)
    child = emit(
        artifact(tmp_path / "child.nc", physical={"quantity_kind": "amount"}), origin=parents(one, two), run_context=RUN
    )
    # The product names no file: one checksum for what each parent had of the day, kept side by side.
    (group,) = fields_of(child)["source_files"]
    assert sorted(checksum for _, checksum in group["checksums"]) == sorted(
        files_checksum([(name, "mark-1") for name in names]) for names in (("a.grib", "b.grib"), ("b.grib", "c.grib"))
    )
    (own,) = fields_of(one)["source_files"]
    assert [entry["name"] for entry in own["files"]] == ["a.grib", "b.grib"]


def test_one_file_with_two_marks_is_kept_twice(tmp_path, monkeypatch):
    first = emit(
        artifact(tmp_path / "first.nc"),
        origin=request(retrievals=(retrieval("a.grib", mark="old"),)),
        run_context=RUN,
    )
    relabel(tmp_path, monkeypatch, option="ratio-1", label="ratio-2")
    second = emit(
        artifact(tmp_path / "second.nc"), origin=request(retrievals=(retrieval("a.grib", mark="new"),)), run_context=RUN
    )
    child = emit(
        artifact(tmp_path / "child.nc", physical={"quantity_kind": "amount"}),
        origin=parents(first, second),
        run_context=RUN,
    )
    groups = fields_of(child)["source_files"]
    assert len(groups) == 1
    assert sorted(checksum for _, checksum in groups[0]["checksums"]) == sorted(
        files_checksum([("a.grib", mark)]) for mark in ("new", "old")
    )


def test_a_retrieval_must_state_every_fact_and_a_missing_mark_is_allowed():
    with pytest.raises(TypeError):
        Retrieval("https://example.org/a", "2026-02-02T00:00:00Z", 10, "0" * 64)  # noqa: S108
    with pytest.raises(TypeError):
        Retrieval(
            "https://example.org/a",
            "2026-02-02T00:00:00Z",
            10,
            "0" * 64,
            "gauges",
            "a",
            ("2026-01-01", "2026-01-01"),
            "area",
        )
    with pytest.raises(RecordError, match="name"):
        retrieval("")
    with pytest.raises(RecordError, match="days"):
        retrieval(days=("2026-01-02", "2026-01-01"))
    assert retrieval(mark=None).mark is None


def test_the_order_of_files_does_not_change_the_record_bytes(tmp_path):
    files = (
        retrieval("a.grib", mark="mark-a"),
        retrieval("b.grib", mark=None),
        retrieval("c.grib", days=("2026-01-02", "2026-01-02")),
    )
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    one = emit(artifact(tmp_path / "one" / "child.nc"), origin=request(retrievals=files), run_context=RUN)
    other = emit(
        artifact(tmp_path / "two" / "child.nc"), origin=request(retrievals=tuple(reversed(files))), run_context=RUN
    )
    assert in_band_bytes(one) == in_band_bytes(other)


def _store_from(tmp_path: Path, name: str, files: tuple[Retrieval, ...]) -> stores.StoredProduct:
    path = emit(artifact(tmp_path / f"{name}.nc"), origin=request(retrievals=files), run_context=RUN)
    return stores.read_store(path)


def test_the_three_source_file_fixtures_and_the_small_reader(tmp_path):
    declared = declare_relation()
    needed = stores.FileNeed("a.grib", ("2026-01-01", "2026-01-01"), "mark-a", area="coverage of the gauges")
    wanted = stores.Request(
        days=("2026-01-01", "2026-01-01"),
        files=(needed,),
        value_versions=current_value_versions(()),
    )

    both_marks = _store_from(
        tmp_path,
        "both",
        (retrieval("a.grib", mark="old"), retrieval("a.grib", mark="mark-a")),
    )
    assert not stores.serves(both_marks, wanted, declared)

    missing_mark = _store_from(tmp_path, "missing", (retrieval("a.grib", mark=None),))
    assert not stores.serves(missing_mark, wanted, declared)

    outside = _store_from(
        tmp_path,
        "outside",
        (
            retrieval("a.grib", mark="mark-a"),
            retrieval("far.grib", days=("2026-01-02", "2026-01-02"), area="another area", mark="old"),
        ),
    )
    assert stores.serves(outside, wanted, declared)


def test_a_step_that_reads_one_day_ahead_changes_the_files_needed_for_days_two_and_three_only(tmp_path):
    declared = declare_relation([AHEAD])
    store = stores.make_store(
        days=("2026-07-01", "2026-07-05"),
        marks={"2026-07-03.nc": "old"},
        steps=(AHEAD,),
    )

    def serves_for(day: str) -> bool:
        first, last = options.days_read([AHEAD], (day, day))
        files = tuple(
            stores.FileNeed(f"{item.isoformat()}.nc", (item.isoformat(), item.isoformat()), "current")
            for item in pd.date_range(first, last, freq="D").date
        )
        return stores.serves(
            store,
            stores.Request(days=(first, last), steps=(AHEAD,), files=files),
            declared,
        )

    assert serves_for("2026-07-01")
    assert not serves_for("2026-07-02")
    assert not serves_for("2026-07-03")
    assert serves_for("2026-07-04")


# The product class and the comparison the declaration states.


def test_a_product_records_its_class_and_the_declaration_compares_the_new_fields_as_ruled():
    declared = declare_relation()
    assert declared.fields["product_class"] == "not_compared"
    assert declared.fields["value_versions"] == "exact"
    assert declared.fields["source_files"] == "contains"
    assert declared.fields["lost_days"] == "exact"
    assert declared.fields["code_identity"] == "not_compared"
    assert declared.fields["config_identity"] == "not_compared"
    assert declared.scopes == {
        "lost_days": "requested_days",
        "value_versions": "used_options_and_shared",
        "source_files": "needed_files",
    }
    assert declared.lost_day_files == {"interval_start": None, "interval_end": -1, "instantaneous": None}


@pytest.mark.parametrize("product_class", ["grid", "time_series"])
def test_the_class_reads_back_from_the_artifact_and_the_sidecar(tmp_path, product_class):
    path = emit(artifact(tmp_path / "a.nc", product_class=product_class), origin=request(), run_context=RUN)
    assert fields_of(path)["product_class"] == product_class
    assert sidecar_field(path, "product_class") == product_class


def test_two_products_that_differ_only_in_code_version_and_configuration_show_both_values(tmp_path):
    one = emit(artifact(tmp_path / "one.nc"), origin=request(), run_context=RunContext("code-a", "config-a"))
    other = emit(artifact(tmp_path / "two.nc"), origin=request(), run_context=RunContext("code-b", "config-b"))
    assert fields_of(one)["code_identity"] == "code-a"
    assert fields_of(other)["config_identity"] == "config-b"
    declared = declare_relation()
    assert declared.fields["code_identity"] == declared.fields["config_identity"] == "not_compared"


# The size of a whole record.


def _made_up_fields() -> dict[str, str]:
    return {
        "source_list": canonical_json([]),
        "step_list": canonical_json([]),
        "requested_span": canonical_json(SPAN),
        "retrieved_span": canonical_json(SPAN),
        "code_identity": canonical_json("code-1"),
        "config_identity": canonical_json("config-1"),
        "value_versions": canonical_json({"options": [], "shared": {"labels": ["shared-1"]}}),
        "lost_days": canonical_json([]),
        "product_class": canonical_json("grid"),
        "units": canonical_json("mm"),
        "timestep": canonical_json("PT2M"),
        "timezone": canonical_json("UTC"),
        "crs": canonical_json("EPSG:4326"),
        "datum": canonical_json("not applicable"),
        "time_stamp_position": canonical_json("interval_start"),
    }


def test_reports_the_size_of_a_whole_record_for_one_day_of_two_minute_files_after_four_derivations(capsys):
    day = "2026-07-01"
    area = "crs=EPSG:4326; x=0..1; y=0..1"
    files = [
        Retrieval(
            f"https://example.org/radar/{day}/{index:02d}.grib",
            "2026-07-02T00:00:00Z",
            1000,
            "0" * 64,
            "radar",
            f"radar_{day}_{index:02d}.grib",
            (day, day),
            area,
            f"mark-{index:02d}",
        )
        for index in range(720)
    ]
    fields = _made_up_fields()
    record = build_record("product-0.nc", fields=fields, inputs=files)
    sizes = [len(record.in_band().encode("utf-8"))]
    for step in range(4):
        parent = ParentRecord(Path(f"product-{step}.nc"), "0" * 64, json.loads(record.sidecar()))
        record = build_record(f"product-{step + 1}.nc", fields=fields, inputs=[parent])
        sizes.append(len(record.in_band().encode("utf-8")))
    sidecar = len(record.sidecar().encode("utf-8"))
    with capsys.disabled():
        print(
            "\nrecord of one day of 720 two-minute files, in kB: "
            f"retrieved {sizes[0] / 1024:.0f}, in artifact after four derivations {sizes[-1] / 1024:.0f}, "
            f"sidecar {sidecar / 1024:.0f}"
        )
    assert sizes[-1] <= 618 * 1024 * 1.25
