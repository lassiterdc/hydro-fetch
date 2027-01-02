"""The time stamp position, calendar time steps and variables without a valid value."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.container import FIELD_PREFIX, RECORD_NAME, open_artifact
from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromParents,
    FromRequest,
    ParentArtifact,
    RunContext,
    emit,
)
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID, SIDECAR_SUFFIX, Retrieval
from hydro_fetch.product.relation import declare_relation
from hydro_fetch.product.schema import SchemaError, declare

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
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
      quantile: {text: an entry of a test, state: enabled_future}
datasets:
  gauges:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: amount, time: period, closing_file: same_day}
      water: {kind: amount, time: period, closing_file: same_day}
    classes: [grid, time_series]
    axes: [valid_time]
    arose: observed
    version: "1"
    first_day: "2026-01-01"
    grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 2, ny: 2}
shared:
  value_version: "1"
  libraries:
    numpy: ["2.4.6"]
    xarray: ["2026.9.0"]
    zarr: ["3.1.6"]
    netcdf4: ["1.7.5"]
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
RUN = RunContext("abc123", "def456", {"host": "node-1"})
RETRIEVAL = Retrieval(
    "https://example.org/unit.nc",
    "2026-02-02T00:00:00Z",
    10,
    "0" * 64,
    "gauges",
    "unit.nc",
    ("2026-01-01", "2026-02-01"),
    "coverage of the gauges",
    "mark-1",
)
HOURLY = pd.date_range("2026-01-01 00:00", periods=3, freq="h")
MONTHLY = pd.date_range("2026-01-01", periods=3, freq="MS")
YEARLY = pd.date_range("2020-01-01", periods=3, freq="YS")
STEP = MethodStep("estimator", "ratio", produces=("rain",))


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def physical(timestep="PT1H", position="instantaneous", timezone="UTC", **extra):
    out = {
        "units": "mm",
        "quantity_kind": "amount",
        "timestep": timestep,
        "timezone": timezone,
        "crs": "EPSG:4326",
        "time_stamp_position": position,
    }
    out.update(extra)
    return out


def without_position():
    facts = physical()
    del facts["time_stamp_position"]
    return facts


def dataset(product_class="grid", times=HOURLY):
    stamps = pd.DatetimeIndex(times)
    if product_class == "grid":
        return xr.Dataset(
            {"rain": (("time", "y", "x"), np.ones((len(stamps), 2, 2)))},
            coords={"time": stamps, "y": [0.0, 1.0], "x": [0.0, 1.0]},
        )
    return xr.Dataset(
        {"water": (("time", "feature"), np.ones((len(stamps), 1)))},
        coords={"time": stamps, "feature": ["A"]},
    )


def artifact(
    path,
    *,
    product_class="grid",
    format="netcdf",
    data=None,
    facts=None,
    extension=None,
):
    if data is None:
        data = dataset(product_class)
    if extension is None:
        extension = {"feature_id": ["A"], "feature_authority": "NOAA CO-OPS"} if product_class == "time_series" else {}
    index = data.indexes.get("time") if "time" in data.indexes else None
    dated = index is not None and pd.api.types.is_datetime64_any_dtype(index)
    stamps = pd.DatetimeIndex(index) if dated else HOURLY
    span = {"valid_time": [stamps[0].isoformat() + "Z", stamps[-1].isoformat() + "Z"]}
    return Artifact(
        data,
        Path(path),
        product_class,
        format,
        span,
        span,
        [str(name) for name in data.data_vars],
        physical=physical() if facts is None else facts,
        extension=extension,
    )


def emit_product(path, **kwargs):
    return emit(
        artifact(path, **kwargs),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [RETRIEVAL], lost_days={}),
        run_context=RUN,
    )


def fields_of(path):
    with open_artifact(path) as opened:
        return {
            str(name)[len(FIELD_PREFIX) :]: json.loads(opened[name].values.item())
            for name in opened.coords
            if str(name).startswith(FIELD_PREFIX) and str(name) != RECORD_NAME
        }


def sidecar_field(path, name):
    document = json.loads(Path(str(path) + SIDECAR_SUFFIX).read_text(encoding="utf-8"))
    root = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
    return json.loads(root[name])


@pytest.mark.parametrize("product_class", ["grid", "time_series"])
def test_a_product_without_the_position_is_refused(tmp_path, product_class):
    with pytest.raises(EmitError, match="time_stamp_position"):
        emit_product(tmp_path / "a.nc", product_class=product_class, facts=without_position())


def test_a_value_outside_the_list_is_refused_wherever_it_is_stated(tmp_path):
    with pytest.raises(EmitError, match="middle"):
        emit_product(tmp_path / "whole.nc", facts=physical(position="middle"))

    data = dataset()
    data["temp"] = (("time", "y", "x"), np.ones((len(HOURLY), 2, 2)))
    facts = physical(position={"rain": "instantaneous", "temp": "middle"})
    with pytest.raises(EmitError, match="middle"):
        emit_product(tmp_path / "variable.nc", data=data, facts=facts)

    attributed = dataset()
    attributed["rain"].attrs["time_stamp_position"] = "middle"
    with pytest.raises(EmitError, match="middle"):
        emit_product(tmp_path / "attribute.nc", data=attributed, facts=without_position())


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_each_value_and_a_mixed_product_read_back_from_file_and_sidecar(tmp_path, format):
    for value in ("interval_start", "interval_end", "instantaneous"):
        path = emit_product(tmp_path / f"{value}.{format}", format=format, facts=physical(position=value))
        assert fields_of(path)["time_stamp_position"] == value
        assert sidecar_field(path, "time_stamp_position") == value
        Path(str(path) + SIDECAR_SUFFIX).unlink()
        assert fields_of(path)["time_stamp_position"] == value

    mixed = dataset()
    mixed["temp"] = (("time", "y", "x"), np.ones((len(HOURLY), 2, 2)))
    facts = physical(
        quantity_kind={"rain": "amount", "temp": "none"},
        position={"rain": "interval_start", "temp": "instantaneous"},
    )
    path = emit_product(tmp_path / f"mixed.{format}", format=format, data=mixed, facts=facts)
    expected = {"rain": "interval_start", "temp": "instantaneous"}
    assert fields_of(path)["time_stamp_position"] == expected
    assert sidecar_field(path, "time_stamp_position") == expected


def test_parents_that_state_one_value_carry_it(tmp_path):
    first = emit_product(tmp_path / "first.nc", facts=physical(position="interval_start"))
    second = emit_product(tmp_path / "second.nc", facts=physical(position="interval_start"))
    child = emit(
        artifact(tmp_path / "child.nc", facts=without_position()),
        origin=FromParents([ParentArtifact(first), ParentArtifact(second)], lost_days={}),
        run_context=RUN,
    )
    assert fields_of(child)["time_stamp_position"] == "interval_start"


def test_parents_that_differ_are_refused_unless_the_child_states_its_own(tmp_path):
    first = emit_product(tmp_path / "first.nc", facts=physical(position="interval_start"))
    second = emit_product(tmp_path / "second.nc", facts=physical(position="interval_end"))
    origin = FromParents([ParentArtifact(first), ParentArtifact(second)], lost_days={})
    with pytest.raises(EmitError, match="time_stamp_position"):
        emit(artifact(tmp_path / "refused.nc", facts=without_position()), origin=origin, run_context=RUN)
    child = emit(
        artifact(tmp_path / "child.nc", facts=physical(position="instantaneous")),
        origin=origin,
        run_context=RUN,
    )
    assert fields_of(child)["time_stamp_position"] == "instantaneous"


def test_a_parent_of_profile_1_0_is_refused_naming_both_versions(tmp_path):
    parent = emit_product(tmp_path / "parent.nc")
    sidecar = Path(str(parent) + SIDECAR_SUFFIX)
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    for entity in document["@graph"]:
        if entity["@id"].startswith(PROFILE_URI + "/"):
            entity["version"] = "1.0"
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(EmitError) as caught:
        emit(
            artifact(tmp_path / "child.nc", facts=physical(position="instantaneous")),
            origin=FromParents([ParentArtifact(parent)], lost_days={}),
            run_context=RUN,
        )
    message = str(caught.value)
    assert "1.0" in message and "3.2" in message


def test_a_parent_without_a_record_is_accepted_only_when_the_child_states_the_position(tmp_path):
    orphan = tmp_path / "orphan.nc"
    dataset().to_netcdf(orphan)
    origin = FromParents([ParentArtifact(orphan)], [STEP], {})
    with pytest.raises(EmitError, match="time_stamp_position"):
        emit(artifact(tmp_path / "refused.nc", facts=without_position()), origin=origin, run_context=RUN)
    child = emit(
        artifact(tmp_path / "child.nc", facts=physical(position="instantaneous")),
        origin=origin,
        run_context=RUN,
    )
    assert fields_of(child)["time_stamp_position"] == "instantaneous"


def test_the_relation_declaration_gives_the_field_as_exact():
    assert declare_relation().fields["time_stamp_position"] == "exact"


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
@pytest.mark.parametrize("product_class", ["grid", "time_series"])
@pytest.mark.parametrize("position", ["interval_start", "instantaneous"])
@pytest.mark.parametrize(("timestep", "times"), [("P1M", MONTHLY), ("P1Y", YEARLY)])
def test_calendar_steps_are_written_and_read_back(tmp_path, format, product_class, position, timestep, times):
    path = emit_product(
        tmp_path / f"a.{format}",
        product_class=product_class,
        format=format,
        data=dataset(product_class, times),
        facts=physical(timestep=timestep, position=position),
    )
    fields = fields_of(path)
    assert fields["timestep"] == timestep
    assert fields["time_stamp_position"] == position
    assert fields["timezone"] == "UTC"
    assert sidecar_field(path, "timestep") == timestep


@pytest.mark.parametrize(
    ("timestep", "position", "timezone", "times", "match"),
    [
        ("P1M", "interval_end", "UTC", MONTHLY, "interval_end"),
        ("P1M", "interval_start", "UTC", pd.DatetimeIndex(["2026-07-15", "2026-08-15"]), "2026-07-15"),
        ("P1M", "interval_start", "UTC", pd.DatetimeIndex(["2026-07-01 12:00", "2026-08-01"]), "12:00"),
        ("P1Y", "interval_start", "UTC", pd.DatetimeIndex(["2026-07-01", "2027-07-01"]), "2026-07-01"),
        ("P1M", "interval_start", "America/New_York", MONTHLY, "America/New_York"),
        ("P3M", "interval_start", "UTC", MONTHLY, "P3M"),
        ("P12M", "interval_start", "UTC", MONTHLY, "P12M"),
    ],
)
def test_calendar_steps_that_do_not_fit_are_refused(tmp_path, timestep, position, timezone, times, match):
    with pytest.raises(EmitError, match=match):
        emit_product(
            tmp_path / "a.nc",
            data=dataset(times=times),
            facts=physical(timestep=timestep, position=position, timezone=timezone),
        )


def test_a_fixed_length_product_is_written_as_before(tmp_path):
    off_grid = pd.date_range("2026-01-01 00:30", periods=3, freq="h")
    path = emit_product(tmp_path / "a.nc", data=dataset(times=off_grid))
    assert fields_of(path)["timestep"] == "PT1H"


def test_a_calendar_product_without_a_time_coordinate_is_refused(tmp_path):
    data = dataset()
    data = data.assign_coords(time=np.arange(len(HOURLY)))
    with pytest.raises(EmitError, match="time coordinate"):
        emit_product(tmp_path / "a.nc", data=data, facts=physical(timestep="P1M", position="interval_start"))


def test_the_time_coordinate_is_the_valid_time_and_not_the_forecast_time(tmp_path):
    stamps = MONTHLY
    data = xr.Dataset(
        {"rain": (("time", "forecast_reference_time"), np.ones((len(stamps), 2)))},
        coords={
            "time": stamps,
            "forecast_reference_time": pd.date_range("2026-01-01 13:00", periods=2, freq="D"),
        },
    )
    path = emit_product(tmp_path / "ok.nc", data=data, facts=physical(timestep="P1M", position="interval_start"))
    assert fields_of(path)["time_stamp_position"] == "interval_start"

    marked = xr.Dataset(
        {"rain": (("analysis_time", "valid_time"), np.ones((2, len(stamps))))},
        coords={
            "valid_time": stamps,
            "analysis_time": pd.date_range("2026-01-01 13:00", periods=2, freq="D"),
        },
    )
    marked["analysis_time"].attrs["standard_name"] = "forecast_reference_time"
    path = emit_product(tmp_path / "marked.nc", data=marked, facts=physical(timestep="P1M", position="interval_start"))
    assert fields_of(path)["timestep"] == "P1M"

    only_forecast = xr.Dataset(
        {"rain": (("forecast_reference_time",), np.ones(2))},
        coords={"forecast_reference_time": stamps[:2]},
    )
    with pytest.raises(EmitError, match="time coordinate"):
        emit_product(
            tmp_path / "only.nc",
            data=only_forecast,
            facts=physical(timestep="P1M", position="interval_start"),
        )


def test_a_variable_without_a_valid_value_is_refused(tmp_path):
    empty = xr.Dataset(
        {"rain": (("time", "y", "x"), np.full((len(HOURLY), 2, 2), np.nan))},
        coords={"time": HOURLY, "y": [0.0, 1.0], "x": [0.0, 1.0]},
    )
    with pytest.raises(EmitError, match="rain"):
        emit_product(tmp_path / "a.nc", data=empty)
    with pytest.raises(SchemaError, match="rain"):
        declare(empty, "grid", physical())


def test_text_and_boolean_values_count_as_valid():
    data = xr.Dataset(
        {
            "label": ("time", np.array(["a", "b", "c"])),
            "flag": ("time", np.array([False, False, False])),
        },
        coords={"time": HOURLY},
    )
    out = declare(data, "grid", physical())
    assert out["time_stamp_position"] == '"instantaneous"'
