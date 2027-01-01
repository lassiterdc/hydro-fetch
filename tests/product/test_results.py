"""The form of a result: what a result holds, what its record states and how it reads back."""

from __future__ import annotations

import json
from importlib import metadata
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import xarray as xr
import yaml

from hydro_fetch.product import options
from hydro_fetch.product.container import RECORD_NAME, open_artifact, payload_digest
from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromProducts,
    FromRequest,
    Result,
    RunContext,
    emit,
)
from hydro_fetch.product.identity import MethodStep, SourceEntry, reconstruct_identity
from hydro_fetch.product.projection import OpenedFile, ProjectionError, open_file, read_parent
from hydro_fetch.product.record import RESULT_PROFILE_URI, ROOT_ID, Retrieval
from hydro_fetch.product.result import (
    RESULT_PATH,
    ProductFiles,
    ResultError,
    left_out_periods,
    limits,
    load_result_form,
    methods,
    periods,
    products_by_role,
)

SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
PHYSICAL = {
    "units": "mm/h",
    "quantity_kind": "rate",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}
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
REDUCE = MethodStep("reducer", "mean", {}, produces=("rain",))
AGREE = MethodStep("compare", "agreement", {"threshold": 0.1, "share": 0.5}, produces=("score",))
RUN = RunContext("rcode", "rcfg", {})


def _registry_text() -> str:
    libraries = {name: [metadata.version(name)] for name in options.LIBRARIES}
    document = {
        "decisions": {
            "reducer": {
                "text": "an entry of a test",
                "owner": "test",
                "policy": "selection_required",
                "options": {
                    "mean": {
                        "text": "an entry of a test",
                        "state": "supported",
                        "gives": "product",
                        "value_version": "1",
                        "implementation": "json:dumps",
                        "window_dependence": {"temporal": "dependent", "spatial": "independent"},
                        "margins": {"input": {"cells": 0, "days_before": 0, "days_after": 0}},
                        "result_grid": {"input": "input"},
                        "kinds": [
                            {
                                "accepts": {"input": {"kind": "rate", "time": "period"}},
                                "gives": {"kind": "rate", "time": "period"},
                            }
                        ],
                    }
                },
            },
            "compare": {
                "text": "an entry of a test",
                "owner": "test",
                "policy": "selection_required",
                "options": {
                    "agreement": {
                        "text": "an entry of a test",
                        "state": "supported",
                        "gives": "result",
                        "value_version": "agreement-1",
                        "implementation": "json:dumps",
                        "roles": {"left": "one", "right": "one"},
                        "kinds": [
                            {
                                "accepts": {
                                    "left": {"kind": "rate", "time": "period"},
                                    "right": {"kind": "rate", "time": "period"},
                                }
                            }
                        ],
                        "vertical_datum": "refused",
                        "settings": {
                            "threshold": {
                                "text": "an entry of a test",
                                "type": "float",
                                "default": 0.1,
                                "ground": "a small amount",
                            },
                            "share": {"text": "an entry of a test", "type": "float", "contested": {"range": [0, 1]}},
                        },
                    }
                },
            },
        },
        "datasets": {
            "gauges": {
                "text": "an entry of a test",
                "state": "supported",
                "quantities": {"rain": {"kind": "rate", "time": "period", "closing_file": "same_day"}},
                "classes": ["grid"],
                "axes": ["valid_time"],
                "arose": "observed",
                "version": "1",
                "first_day": "2026-01-01",
                "grid": {"crs": "EPSG:4326", "x": [0, 1], "y": [0, 1], "nx": 2, "ny": 2},
            }
        },
        "shared": {"value_version": "1", "libraries": libraries},
        "units": {"rate": "mm/h", "amount": "mm", "level": "m"},
    }
    return yaml.safe_dump(document, sort_keys=False)


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(_registry_text(), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def _artifact(path: Path, *, value: float = 1.0, format: str = "netcdf") -> Artifact:
    data = xr.Dataset({"rain": ("x", np.full(3, value, dtype="float32"), {"units": "mm/h"})})
    return Artifact(data, path, "grid", format, SPAN, SPAN, ["rain"], physical=PHYSICAL)


def product(
    directory: Path,
    name: str = "a.nc",
    *,
    value: float = 1.0,
    format: str = "netcdf",
    steps: tuple[MethodStep, ...] = (),
    run: RunContext = RUN,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return emit(
        _artifact(directory / name, value=value, format=format),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [RETRIEVAL], steps, {}),
        run_context=run,
    )


def result_data() -> xr.Dataset:
    return xr.Dataset(
        {
            "total": xr.DataArray(np.float64(3.5), attrs={"units": "mm"}),
            "table": (("row",), np.array([1.0, 2.0], dtype="float32"), {"units": "mm"}),
            "series": (("time",), np.array([1.0, 2.0, 3.0], dtype="float32"), {"units": "mm/h"}),
            "map": (("y", "x"), np.arange(4.0, dtype="float32").reshape(2, 2), {"units": "mm", "crs": "EPSG:4326"}),
        },
        coords={
            "row": ("row", np.array(["alice", "bob"], dtype="<U5")),
            "time": np.array(["2026-01-01", "2026-01-02", "2026-01-03"], dtype="datetime64[ns]"),
            "x": [0.0, 1.0],
            "y": [0.0, 1.0],
        },
    )


_UNSET = object()


def write_result(
    directory: Path,
    name: str = "r.nc",
    *,
    data: xr.Dataset | None = None,
    format: str = "netcdf",
    inputs: Any = None,
    steps: tuple[MethodStep, ...] = (AGREE,),
    periods: Any = ("2026-01-01/2026-01-02",),
    left_out: Any = (),
    limits_value: Any = _UNSET,
    run: RunContext = RUN,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if data is None:
        data = xr.Dataset({"score": ("x", np.array([0.5, 0.5], dtype="float64"), {"units": "1"})})
    if inputs is None:
        source = product(directory / "inputs", f"{Path(name).stem}-input.nc", value=1.0)
        inputs = {"left": [str(source)]}
    if limits_value is _UNSET:
        limits_value = {"share": 0.5}
    origin = FromProducts(inputs, steps, periods, left_out, limits_value)
    return emit(Result(data, directory / name, format, list(data.data_vars)), origin=origin, run_context=run)


def root_field(record: dict[str, Any], name: str) -> Any:
    root = next(entity for entity in record["@graph"] if entity["@id"] == ROOT_ID)
    return json.loads(root[name])


def in_band(path: Path) -> str:
    with open_artifact(path, decode=False) as data:
        values = data[RECORD_NAME].values
        return values.item() if values.ndim == 0 else values.tobytes().decode("utf-8")


def load_text(value: Any) -> np.ndarray:
    array = np.asarray(value)
    if array.ndim == 0:
        return np.array(str(array.item()))
    return np.array([str(item) for item in array.tolist()])


@pytest.mark.parametrize(("format", "suffix"), [("netcdf", ".nc"), ("zarr", ".zarr")])
def test_a_result_holds_numbers_tables_series_and_maps_and_reads_back_equal(tmp_path, format, suffix):
    data = result_data()
    path = write_result(tmp_path, "r" + suffix, data=data, format=format)
    with open_file(path) as opened:
        assert opened.sort == "result"
        assert opened.record is not None
        back = opened.values
        for name, variable in data.data_vars.items():
            expected = variable.values
            got = back[name].values
            if expected.dtype.kind in "US":
                assert np.array_equal(load_text(got), load_text(expected))
            else:
                assert np.array_equal(got, expected, equal_nan=True)
            assert back[name].attrs.get("units") == variable.attrs.get("units")
        assert np.array_equal(load_text(back["row"].values), load_text(data["row"].values))
        assert np.array_equal(back["time"].values, data["time"].values)
        assert np.allclose(back["x"].values, data["x"].values)
        assert opened.record is not None
    assert not (tmp_path / ("r" + suffix + ".tmp")).exists()


@pytest.mark.parametrize(("format", "suffix"), [("netcdf", ".nc"), ("zarr", ".zarr")])
def test_a_number_without_a_unit_is_refused_naming_the_variable(tmp_path, format, suffix):
    data = xr.Dataset({"amount": ("x", np.array([1.0, 2.0], dtype="float64"))})
    target = tmp_path / ("bad" + suffix)
    with pytest.raises(EmitError) as refused:
        write_result(tmp_path, target.name, data=data, format=format)
    assert "amount" in str(refused.value) and "unit" in str(refused.value)
    assert not target.exists()
    assert not target.with_name(target.name + ".provenance.json").exists()


PACKED = xr.DataArray(np.array([0.0, np.nan]), dims="x", attrs={"units": "mm"})
PACKED.encoding.update(dtype="int16", scale_factor=0.1)


@pytest.mark.parametrize(
    "variable",
    [
        ("count", xr.DataArray(np.array([0, 1]), dims="x", attrs={"units": "1"})),
        ("packed", PACKED),
    ],
    ids=["integer_without_marker", "packed_float_without_marker"],
)
def test_a_variable_whose_missing_value_is_not_marked_is_refused_naming_it(tmp_path, variable):
    name, values = variable
    target = tmp_path / "bad.nc"
    with pytest.raises(EmitError) as refused:
        write_result(tmp_path, target.name, data=xr.Dataset({name: values}))
    assert name in str(refused.value)
    assert not target.exists()


def test_an_integer_count_with_a_missing_marker_writes_and_reads_back(tmp_path):
    data = xr.Dataset({"count": ("x", np.array([0, 1], dtype="int32"), {"units": "1"})})
    data["count"].encoding["_FillValue"] = -1
    path = write_result(tmp_path, "count.nc", data=data)
    with open_file(path) as opened:
        assert list(opened.values["count"].values) == [0, 1]
        assert root_field(opened.record, "units") == {"count": "1"}


def test_a_result_states_the_physical_facts_its_variables_have_and_asks_for_none(tmp_path):
    data = xr.Dataset(
        {
            "number": ("x", np.array([1.0, 2.0], dtype="float64"), {"units": "1"}),
            "series": (
                ("time",),
                np.array([1.0, 2.0], dtype="float32"),
                {
                    "units": "mm/h",
                    "timestep": "PT1H",
                    "timezone": "UTC",
                    "time_stamp_position": "interval_start",
                },
            ),
            "map": (
                ("y", "x"),
                np.zeros((2, 2), dtype="float32"),
                {"units": "mm", "crs": "EPSG:4326", "datum": "NAVD88"},
            ),
        },
        coords={
            "time": np.array(["2026-01-01", "2026-01-02"], dtype="datetime64[ns]"),
            "x": [0.0, 1.0],
            "y": [0.0, 1.0],
        },
    )
    path = write_result(tmp_path, "facts.nc", data=data)
    with open_file(path) as opened:
        assert root_field(opened.record, "crs") == "EPSG:4326"
        assert root_field(opened.record, "datum") == "NAVD88"
        assert root_field(opened.record, "timestep") == "PT1H"
        assert root_field(opened.record, "timezone") == "UTC"
        assert root_field(opened.record, "time_stamp_position") == "interval_start"
        assert root_field(opened.record, "units") == {"number": "1", "series": "mm/h", "map": "mm"}

    plain = xr.Dataset({"number": ("x", np.array([1.0, 2.0], dtype="float64"), {"units": "1"})})
    other = write_result(tmp_path, "plain.nc", data=plain)
    with open_file(other) as opened:
        root = next(entity for entity in opened.record["@graph"] if entity["@id"] == ROOT_ID)
        for name in ("timestep", "timezone", "crs", "datum", "time_stamp_position"):
            assert name not in root


@pytest.mark.parametrize(("format", "suffix"), [("netcdf", ".nc"), ("zarr", ".zarr")])
def test_one_reader_gives_sort_values_and_record_with_and_without_the_sidecar(tmp_path, format, suffix):
    product_path = product(tmp_path, "a" + suffix, format=format)
    result_path = write_result(tmp_path, "r" + suffix, format=format)

    with open_file(product_path) as beside:
        assert beside.sort == "product"
        beside_values = beside.values.load()
        product_beside = beside.record
    with open_artifact(product_path) as artifact:
        assert artifact.load().identical(beside_values)
    assert product_beside == read_parent(product_path).document
    with open_file(result_path) as beside:
        assert beside.sort == "result"
        result_beside = beside.record

    product_path.with_name(product_path.name + ".provenance.json").rename(tmp_path / "product.record")
    result_path.with_name(result_path.name + ".provenance.json").rename(tmp_path / "result.record")

    with open_file(product_path) as alone:
        assert alone.sort == "product"
        assert alone.record == product_beside
        assert alone.record is not None
        assert alone.values.load().identical(beside_values)
    with open_file(result_path) as alone:
        assert alone.sort == "result"
        assert alone.record == result_beside
        assert alone.record is not None
        assert root_field(alone.record, "products") == root_field(result_beside, "products")


def test_two_runs_of_one_request_stand_in_two_roles_told_apart_by_digest(tmp_path):
    first = product(tmp_path, "a.nc", value=1.0)
    second = product(tmp_path, "b.nc", value=2.0)
    assert reconstruct_identity(first).fields() == reconstruct_identity(second).fields()
    assert payload_digest(first) != payload_digest(second)

    target = write_result(tmp_path, "r.nc", inputs={"left": [ProductFiles([first])], "right": [ProductFiles([second])]})
    digests = {first.name: payload_digest(first), second.name: payload_digest(second)}

    # The products have been moved away before the result is read.
    first.rename(tmp_path / "gone-a.nc")
    second.rename(tmp_path / "gone-b.nc")
    with open_file(target) as opened:
        assert opened.sort == "result"
        roles = products_by_role(opened.record)
        assert set(roles) == {"left", "right"}
        for role, name in (("left", "a.nc"), ("right", "b.nc")):
            entry = roles[role][0]
            assert [(file.name, file.digest) for file in entry.files] == [(name, digests[name])]
            assert entry.identity is not None
            assert entry.records
            assert entry.identity.fields() == reconstruct_identity(tmp_path / f"gone-{name}").fields()
            root = next(entity for entity in entry.records[0]["@graph"] if entity["@id"] == ROOT_ID)
            for field in ("value_versions", "source_files", "lost_days", "source_list", "step_list"):
                assert field in root
    assert root_field(opened.record, "chain_complete") is True


def test_a_product_of_two_files_keeps_both_and_files_in_two_roles_or_of_equal_content_stay(tmp_path):
    first = product(tmp_path, "a.nc", value=1.0)
    twin = product(tmp_path, "b.nc", value=1.0)

    path = write_result(
        tmp_path,
        "r.nc",
        inputs={
            "together": [ProductFiles([first, twin])],
            "same_twice": [ProductFiles([first, first])],
            "twice": [first, first],
            "equal": [first, twin],
        },
    )
    with open_file(path) as opened:
        roles = products_by_role(opened.record)
        together = roles["together"][0]
        assert sorted(file.name for file in together.files) == ["a.nc", "b.nc"]
        assert together.files[0].digest == together.files[1].digest
        assert len(together.records) == 2
        assert together.identity is not None
        same_twice = roles["same_twice"][0]
        assert [file.name for file in same_twice.files] == ["a.nc", "a.nc"]
        assert len(same_twice.records) == 1
        assert all(file.name == "a.nc" for product_entry in roles["twice"] for file in product_entry.files)
        assert len(roles["twice"]) == 2
        assert [product_entry.files[0].digest for product_entry in roles["equal"]] == [
            together.files[0].digest,
            together.files[0].digest,
        ]
        assert all(len(product_entry.files) == 1 for product_entry in roles["equal"])


def test_a_product_without_a_record_stands_in_a_role_and_the_history_is_incomplete(tmp_path):
    bare = tmp_path / "bare.nc"
    xr.Dataset({"rain": ("x", np.ones(3, dtype="float32"))}).to_netcdf(bare)
    path = write_result(tmp_path, "r.nc", inputs={"left": [bare]})
    with open_file(path) as opened:
        assert root_field(opened.record, "chain_complete") is False
        entry = products_by_role(opened.record)["left"][0]
        assert entry.identity is None
        assert entry.records == ()
        assert [file.name for file in entry.files] == ["bare.nc"]


def test_methods_read_back_in_order_with_option_settings_value_version_and_variables(tmp_path):
    path = write_result(tmp_path, "r.nc", steps=(REDUCE, AGREE))
    with open_file(path) as opened:
        read = methods(opened.record)
        assert [(method.decision, method.option) for method in read] == [
            ("reducer", "mean"),
            ("compare", "agreement"),
        ]
        assert read[0].produces == ("rain",)
        assert read[0].value_version == "1"
        assert read[1].produces == ("score",)
        assert read[1].value_version == "agreement-1"
        assert read[1].settings == {"threshold": 0.1, "share": 0.5}
        versions = root_field(opened.record, "value_versions")
        assert versions == {
            "options": [
                {"decision": "compare", "option": "agreement", "labels": ["agreement-1"]},
                {"decision": "reducer", "option": "mean", "labels": ["1"]},
            ],
            "shared": {"labels": ["1"]},
        }


def test_periods_left_out_periods_and_limits_read_back_as_given(tmp_path):
    given = ("2026-01-01/2026-01-02", ["2026-02-01", "2026-02-03"])
    left = ("2026-03-01/2026-03-02",)
    bounds = {"share": 0.5, "maximum": 100}
    path = write_result(tmp_path, "r.nc", periods=given, left_out=left, limits_value=bounds)
    with open_file(path) as opened:
        assert periods(opened.record) == list(given)
        assert left_out_periods(opened.record) == list(left)
        assert limits(opened.record) == bounds

    empty = write_result(tmp_path, "e.nc", periods=(), left_out=(), limits_value={})
    with open_file(empty) as opened:
        assert periods(opened.record) == []
        assert left_out_periods(opened.record) == []
        assert limits(opened.record) == {}


@pytest.mark.parametrize("left_out", ["periods", "left_out_periods", "limits"])
def test_leaving_out_a_statement_of_periods_or_limits_is_refused(tmp_path, left_out):
    fields: dict[str, Any] = {"inputs": {}, "steps": (AGREE,), "periods": [], "left_out_periods": [], "limits": {}}
    del fields[left_out]
    origin = FromProducts(**fields)
    data = xr.Dataset({"score": ("x", np.array([0.5], dtype="float64"), {"units": "1"})})
    target = tmp_path / "r.nc"
    with pytest.raises(EmitError) as refused:
        emit(Result(data, target, "netcdf", ["score"]), origin=origin, run_context=RUN)
    assert left_out in str(refused.value)
    assert not target.exists()


def test_a_result_names_at_least_one_result_option_and_takes_a_product_option_beside_it(tmp_path):
    data = xr.Dataset({"score": ("x", np.array([0.5], dtype="float64"), {"units": "1"})})
    product_only = FromProducts({}, (REDUCE,), [], [], {})
    target = tmp_path / "bad.nc"
    with pytest.raises(EmitError) as refused:
        emit(Result(data, target, "netcdf", ["score"]), origin=product_only, run_context=RUN)
    assert "result" in str(refused.value)
    assert not target.exists()
    both = write_result(tmp_path, "good.nc", steps=(REDUCE, AGREE), data=data)
    with open_file(both) as opened:
        assert [method.option for method in methods(opened.record)] == ["mean", "agreement"]


def test_a_mismatched_pair_of_artifact_and_origin_is_refused(tmp_path):
    data = xr.Dataset({"score": ("x", np.array([0.5], dtype="float64"), {"units": "1"})})
    target = tmp_path / "bad.nc"
    with pytest.raises(EmitError):
        emit(
            Result(data, target, "netcdf", ["score"]),
            origin=FromRequest(SourceEntry("gauges", "1", "o"), [RETRIEVAL], [], {}),
            run_context=RUN,
        )
    with pytest.raises(EmitError):
        emit(_artifact(tmp_path / "bad2.nc"), origin=FromProducts({}, (AGREE,), [], [], {}), run_context=RUN)
    assert not target.exists()


def test_the_order_of_products_and_files_does_not_change_the_record(tmp_path):
    first = product(tmp_path, "a.nc", value=1.0)
    second = product(tmp_path, "b.nc", value=2.0)
    forward = write_result(
        tmp_path / "one",
        "r.nc",
        inputs={"left": [ProductFiles([first, second])], "right": [second]},
        run=RunContext("rcode", "rcfg", {"host": "h1", "run_end": "2026-02-03T00:00:00Z"}),
    )
    backward = write_result(
        tmp_path / "two",
        "r.nc",
        inputs={"right": [second], "left": [ProductFiles([second, first])]},
        run=RunContext("rcode", "rcfg", {"host": "h1", "run_end": "2026-02-03T00:00:00Z"}),
    )
    assert in_band(forward) == in_band(backward)


def test_facts_of_a_run_stand_beside_the_result_and_neither_from_its_products(tmp_path):
    product_run = RunContext(
        "pcode",
        "pcfg",
        {"host": "product-host", "run_start": "2026-02-02T00:00:00Z", "run_end": "2026-02-03T00:00:00Z"},
    )
    source = product(tmp_path, "a.nc", run=product_run)
    result_run = RunContext("rcode", "rcfg", {"host": "result-host", "run_end": "2026-02-04T00:00:00Z"})
    beside = write_result(tmp_path / "beside", "r.nc", inputs={"left": [source]}, run=result_run)
    source.with_name(source.name + ".provenance.json").unlink()
    alone = write_result(tmp_path / "alone", "r.nc", inputs={"left": [source]}, run=result_run)

    inside_beside = in_band(beside)
    inside_alone = in_band(alone)
    assert inside_beside == inside_alone
    for text in (inside_beside,):  # the record inside the file holds neither the product's run nor its own
        assert "product-host" not in text
        assert "2026-02-03T00:00:00Z" not in text
        assert "result-host" not in text
        assert "2026-02-04T00:00:00Z" not in text
    for path in (beside, alone):
        sidecar = path.with_name(path.name + ".provenance.json").read_text(encoding="utf-8")
        assert "process-host" not in sidecar
        assert "product-host" not in sidecar
        assert "2026-02-03T00:00:00Z" not in sidecar
        assert "result-host" in sidecar
        assert "2026-02-04T00:00:00Z" in sidecar


def test_a_result_states_the_version_of_its_own_form(tmp_path):
    path = write_result(tmp_path, "r.nc")
    form = load_result_form()
    assert form.version == "1.1"
    assert RESULT_PATH.name == "result.yaml"
    with open_file(path) as opened:
        root = next(entity for entity in opened.record["@graph"] if entity["@id"] == ROOT_ID)
        declared = root["conformsTo"]["@id"]
        assert declared == f"{RESULT_PROFILE_URI}/{form.version}"
        profile_entity = next(entity for entity in opened.record["@graph"] if entity["@id"] == declared)
        assert profile_entity["version"] == form.version
        assert root_field(opened.record, "code_identity") == "rcode"
        assert root_field(opened.record, "config_identity") == "rcfg"


def test_a_later_minor_result_form_version_is_read_and_a_later_major_is_refused(tmp_path):
    path = write_result(tmp_path, "r.nc")
    sidecar = path.with_name(path.name + ".provenance.json")

    def rewrite(version: str) -> None:
        document = json.loads(sidecar.read_text(encoding="utf-8"))
        new = f"{RESULT_PROFILE_URI}/{version}"
        for entity in document["@graph"]:
            if entity["@id"].startswith(RESULT_PROFILE_URI + "/"):
                entity["@id"] = new
                entity["version"] = version
            if entity["@id"] == ROOT_ID:
                entity["conformsTo"] = {"@id": new}
        sidecar.write_text(json.dumps(document), encoding="utf-8")

    rewrite("1.5")
    with open_file(path) as opened:
        assert opened.sort == "result"
    rewrite("2.0")
    with pytest.raises((ProjectionError, ResultError)) as refused:
        open_file(path)
    message = str(refused.value)
    assert "2.0" in message and "1.1" in message


def test_a_product_is_not_written_from_products_and_a_result_is_not_opened_as_a_product(tmp_path):
    result_path = write_result(tmp_path, "r.nc")
    with pytest.raises(ProjectionError):
        read_parent(result_path)
    with pytest.raises(ValueError):
        reconstruct_identity(result_path)


def test_open_file_is_the_one_reader_of_a_result(tmp_path):
    path = write_result(tmp_path, "r.nc")
    with open_file(path) as opened:
        assert isinstance(opened, OpenedFile)
        assert opened.sort == "result"
        assert "score" in opened.values
