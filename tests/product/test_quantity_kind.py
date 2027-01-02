"""The kind of a variable: its recorded field, the check along each path and the unit of a kind."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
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
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval
from hydro_fetch.product.relation import declare_relation
from hydro_fetch.product.transform import Disposition, identity_map

REGISTRY = """
decisions:
  reducer:
    text: an entry of a test
    owner: resampling
    policy: selection_required
    options:
      total:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: "m:f"
        window_dependence: {temporal: dependent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: rate, time: period}}
            gives: {kind: amount, time: period}
      smooth:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        datum_from: input
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: rate, time: period}}
            gives: {kind: rate, time: period}
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
          - accepts: {input: {kind: level, time: instant}}
            gives: {kind: level, time: instant}
          - accepts: {input: {kind: level, time: period}}
            gives: {kind: level, time: period}
      quantile: {text: an entry of a test, state: enabled_future}
datasets:
  mixed:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: rate, time: period, closing_file: same_day}
      stage: {kind: level, time: instant}
    classes: [grid]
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
SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
RUN = RunContext("abc123", "def456", {"host": "node-1"})
RETRIEVAL = Retrieval(
    "https://example.org/unit.grib",
    "2026-02-02T00:00:00Z",
    10,
    "0" * 64,
    "mixed",
    "unit.grib",
    ("2026-01-01", "2026-01-01"),
    "coverage of the mixed source",
    "mark-1",
)
FORMATS = ["netcdf", "zarr"]


def write_registry(path: Path, text: str = REGISTRY) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = write_registry(tmp_path_factory.mktemp("registry") / "options.yaml")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def physical(kinds="rate", units="mm/h", position="interval_start"):
    return {
        "units": units,
        "quantity_kind": kinds,
        "timestep": "PT1H",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": position,
    }


def dataset(columns):
    return xr.Dataset(
        {name: (("time", "x"), np.ones((3, 2))) for name in columns},
        coords={"time": np.arange(3), "x": [0.0, 1.0]},
    )


def artifact(path, data, facts):
    return Artifact(
        data,
        path,
        "grid",
        "netcdf" if str(path).endswith(".nc") else "zarr",
        SPAN,
        SPAN,
        [str(name) for name in data.data_vars],
        physical=facts,
    )


def request(quantities=None, steps=()):
    return FromRequest(SourceEntry("mixed", "1", "observed"), [RETRIEVAL], steps, {}, quantities or {})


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


@pytest.mark.parametrize("format", FORMATS)
def test_a_rate_and_a_flag_read_back_from_the_file_and_from_the_sidecar(tmp_path, format):
    data = dataset(["rain", "flag"])
    facts = physical(kinds={"rain": "rate", "flag": "none"}, units={"rain": "mm/h", "flag": "1"})
    path = emit(artifact(tmp_path / f"a.{format}", data, facts), origin=request(), run_context=RUN)
    expected = {"rain": "rate", "flag": "none"}
    assert fields_of(path)["quantity_kind"] == expected
    assert sidecar_field(path, "quantity_kind") == expected
    Path(str(path) + SIDECAR_SUFFIX).unlink()
    assert fields_of(path)["quantity_kind"] == expected


def test_mixed_retrieval_refuses_rain_as_a_level_and_stage_as_a_rate(tmp_path):
    data = dataset(["rain", "stage"])
    rain_level = physical(kinds={"rain": "level", "stage": "level"}, units={"rain": "m", "stage": "m"})
    with pytest.raises(EmitError, match="rain"):
        emit(artifact(tmp_path / "a.nc", data, rain_level), origin=request(), run_context=RUN)
    stage_rate = physical(kinds={"rain": "rate", "stage": "rate"}, units={"rain": "mm/h", "stage": "mm/h"})
    with pytest.raises(EmitError, match="stage"):
        emit(artifact(tmp_path / "b.nc", data, stage_rate), origin=request(), run_context=RUN)
    assert list(tmp_path.iterdir()) == []
    good = physical(kinds={"rain": "rate", "stage": "level"}, units={"rain": "mm/h", "stage": "m"})
    path = emit(artifact(tmp_path / "c.nc", data, good), origin=request(), run_context=RUN)
    assert fields_of(path)["quantity_kind"] == {"rain": "rate", "stage": "level"}


def test_mixed_after_a_step_refuses_rain_as_a_level_and_stage_as_a_rate(tmp_path):
    data = dataset(["rain", "stage"])
    step = MethodStep("reducer", "smooth", produces=("stage",))
    good = physical(kinds={"rain": "rate", "stage": "level"}, units={"rain": "mm/h", "stage": "m"})
    path = emit(artifact(tmp_path / "a.nc", data, good), origin=request(steps=[step]), run_context=RUN)
    assert fields_of(path)["quantity_kind"] == {"rain": "rate", "stage": "level"}

    sum_step = MethodStep("reducer", "total", produces=("rain",))
    rain_level = physical(kinds={"rain": "level", "stage": "level"}, units={"rain": "m", "stage": "m"})
    with pytest.raises(EmitError, match="rain"):
        emit(artifact(tmp_path / "b.nc", data, rain_level), origin=request(steps=[sum_step]), run_context=RUN)

    stage_rate = physical(kinds={"rain": "rate", "stage": "rate"}, units={"rain": "mm/h", "stage": "mm/h"})
    with pytest.raises(EmitError, match="stage"):
        emit(artifact(tmp_path / "c.nc", data, stage_rate), origin=request(steps=[step]), run_context=RUN)
    assert not (tmp_path / "b.nc").exists() and not (tmp_path / "c.nc").exists()


def test_mixed_after_a_second_write_refuses_rain_as_a_level_and_stage_as_a_rate(tmp_path):
    data = dataset(["rain", "stage"])
    good = physical(kinds={"rain": "rate", "stage": "level"}, units={"rain": "mm/h", "stage": "m"})
    parent = emit(artifact(tmp_path / "parent.nc", data, good), origin=request(), run_context=RUN)
    origin = FromParents([ParentArtifact(parent)], lost_days={})

    rain_level = physical(kinds={"rain": "level", "stage": "level"}, units={"rain": "m", "stage": "m"})
    with pytest.raises(EmitError, match="rain"):
        emit(artifact(tmp_path / "a.nc", data, rain_level), origin=origin, run_context=RUN)
    stage_rate = physical(kinds={"rain": "rate", "stage": "rate"}, units={"rain": "mm/h", "stage": "mm/h"})
    with pytest.raises(EmitError, match="stage"):
        emit(artifact(tmp_path / "b.nc", data, stage_rate), origin=origin, run_context=RUN)
    assert not (tmp_path / "a.nc").exists() and not (tmp_path / "b.nc").exists()
    child = emit(artifact(tmp_path / "c.nc", data, good), origin=origin, run_context=RUN)
    assert fields_of(child)["quantity_kind"] == {"rain": "rate", "stage": "level"}


def test_a_quantity_mapped_by_name_states_its_kind(tmp_path):
    data = dataset(["depth"])
    facts = physical(kinds="rate", units="mm/h")
    path = emit(
        artifact(tmp_path / "a.nc", data, facts),
        origin=request(quantities={"depth": "rain"}),
        run_context=RUN,
    )
    assert fields_of(path)["quantity_kind"] == "rate"
    wrong = physical(kinds="level", units="m")
    with pytest.raises(EmitError, match="depth"):
        emit(
            artifact(tmp_path / "b.nc", data, wrong),
            origin=request(quantities={"depth": "rain"}),
            run_context=RUN,
        )
    assert not (tmp_path / "b.nc").exists()


def test_a_missing_or_unknown_kind_is_refused_naming_the_variable(tmp_path):
    data = dataset(["rain"])
    facts = physical()
    del facts["quantity_kind"]
    with pytest.raises(EmitError, match="rain"):
        emit(artifact(tmp_path / "a.nc", data, facts), origin=request(), run_context=RUN)
    with pytest.raises(EmitError, match="rain"):
        emit(artifact(tmp_path / "b.nc", data, physical(kinds="wibble")), origin=request(), run_context=RUN)
    assert list(tmp_path.iterdir()) == []


def test_none_for_every_variable_of_a_product_the_registry_gives_is_refused(tmp_path):
    data = dataset(["rain"])
    with pytest.raises(EmitError, match="rain"):
        emit(
            artifact(tmp_path / "a.nc", data, physical(kinds="none", units="1")),
            origin=request(),
            run_context=RUN,
        )
    assert list(tmp_path.iterdir()) == []


def test_a_sum_of_a_rate_states_an_amount_and_no_file_is_left_on_refusal(tmp_path):
    step = MethodStep("reducer", "total", produces=("rain",))
    data = dataset(["rain"])
    path = emit(
        artifact(tmp_path / "a.nc", data, physical(kinds="amount", units="mm")),
        origin=request(steps=[step]),
        run_context=RUN,
    )
    assert fields_of(path)["quantity_kind"] == "amount"
    with pytest.raises(EmitError, match="rain"):
        emit(
            artifact(tmp_path / "b.nc", data, physical(kinds="rate", units="mm/h")),
            origin=request(steps=[step]),
            run_context=RUN,
        )
    assert not (tmp_path / "b.nc").exists()


def test_mixed_renamed_variable_passes_with_its_mapping_and_is_refused_without_one(tmp_path):
    step = MethodStep("reducer", "total", produces=("rain_total",))
    data = dataset(["rain", "stage", "rain_total"])
    facts = physical(
        kinds={"rain": "rate", "stage": "level", "rain_total": "amount"},
        units={"rain": "mm/h", "stage": "m", "rain_total": "mm"},
    )
    mapped = MethodStep("reducer", "total", produces=("rain_total",), uses={"rain_total": {"input": "rain"}})
    path = emit(artifact(tmp_path / "a.nc", data, facts), origin=request(steps=[mapped]), run_context=RUN)
    assert fields_of(path)["quantity_kind"]["rain_total"] == "amount"

    with pytest.raises(EmitError) as refused:
        emit(artifact(tmp_path / "b.nc", data, facts), origin=request(steps=[step]), run_context=RUN)
    message = str(refused.value)
    assert "rain_total" in message and "reducer=total" in message and "input" in message
    assert not (tmp_path / "b.nc").exists()


def test_a_step_that_makes_only_a_flag_is_refused(tmp_path):
    data = dataset(["flag"])
    step = MethodStep("reducer", "smooth", produces=("smooth",), uses={"smooth": {}})
    with pytest.raises(EmitError, match="flag"):
        emit(
            artifact(tmp_path / "a.nc", data, physical(kinds="none", units="1")),
            origin=request(steps=[step]),
            run_context=RUN,
        )
    assert list(tmp_path.iterdir()) == []


def test_after_a_second_write_the_recorded_kind_is_checked(tmp_path):
    source = emit(
        artifact(tmp_path / "a.nc", dataset(["rain"]), physical()),
        origin=request(),
        run_context=RUN,
    )
    child_facts = physical(kinds="level", units="m")
    with pytest.raises(EmitError, match="rain"):
        emit(
            artifact(tmp_path / "b.nc", dataset(["rain"]), child_facts),
            origin=FromParents([ParentArtifact(source)], lost_days={}),
            run_context=RUN,
        )
    good = emit(
        artifact(tmp_path / "c.nc", dataset(["rain"]), physical()),
        origin=FromParents([ParentArtifact(source)], lost_days={}),
        run_context=RUN,
    )
    assert fields_of(good)["quantity_kind"] == "rate"

    left_out = physical()
    del left_out["quantity_kind"]
    with pytest.raises(EmitError, match="rain"):
        emit(
            artifact(tmp_path / "d.nc", dataset(["rain"]), left_out),
            origin=FromParents([ParentArtifact(source)], lost_days={}),
            run_context=RUN,
        )
    assert not (tmp_path / "d.nc").exists()


def test_a_file_without_a_record_states_the_kind_its_writer_gives(tmp_path):
    orphan = tmp_path / "orphan.nc"
    dataset(["rain"]).to_netcdf(orphan)
    step = MethodStep("reducer", "smooth", produces=("rain",))
    depth = emit(
        artifact(tmp_path / "depth.nc", dataset(["rain"]), physical(kinds="amount", units="m")),
        origin=FromParents([ParentArtifact(orphan)], [step], {}),
        run_context=RUN,
    )
    level = emit(
        artifact(tmp_path / "level.nc", dataset(["rain"]), physical(kinds="level", units="m")),
        origin=FromParents([ParentArtifact(orphan)], [step], {}),
        run_context=RUN,
    )
    assert fields_of(depth)["quantity_kind"] == "amount"
    assert fields_of(level)["quantity_kind"] == "level"
    assert fields_of(depth)["units"] == fields_of(level)["units"] == "m"


def test_an_option_no_longer_in_the_registry_lets_the_statement_stand(tmp_path, tmp_path_factory, monkeypatch):
    step = MethodStep("reducer", "total", produces=("rain",))
    source = emit(
        artifact(tmp_path / "a.nc", dataset(["rain"]), physical(kinds="amount", units="mm")),
        origin=request(steps=[step]),
        run_context=RUN,
    )
    changed = REGISTRY.replace(
        "      total:\n        text: an entry of a test\n        state: supported",
        "      total:\n        text: an entry of a test\n        state: enabled_future",
    ).replace(
        '        gives: product\n        value_version: "1"\n        implementation: "m:f"\n'
        "        window_dependence: {temporal: dependent, spatial: independent}\n"
        "        margins:\n          input: {cells: 0, days_before: 0, days_after: 0}\n"
        "        result_grid: {input: input}\n"
        "        kinds:\n          - accepts: {input: {kind: rate, time: period}}\n"
        "            gives: {kind: amount, time: period}\n",
        "",
        1,
    )
    path = write_registry(tmp_path_factory.mktemp("changed") / "options.yaml", changed)
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    child = emit(
        artifact(tmp_path / "child.nc", dataset(["rain"]), physical(kinds="rate", units="mm/h")),
        origin=FromParents([ParentArtifact(source)], lost_days={}),
        run_context=RUN,
    )
    assert fields_of(child)["quantity_kind"] == "rate"


def test_the_unit_of_a_kind_is_checked_and_named(tmp_path):
    data = dataset(["rain"])
    with pytest.raises(EmitError) as refused:
        emit(
            artifact(tmp_path / "a.nc", data, physical(kinds="rate", units="in/h")),
            origin=request(),
            run_context=RUN,
        )
    message = str(refused.value)
    assert all(word in message for word in ("rain", "rate", "in/h", "mm/h"))
    assert list(tmp_path.iterdir()) == []

    with pytest.raises(EmitError) as summed:
        emit(
            artifact(tmp_path / "b.nc", data, physical(kinds="amount", units="mm/h")),
            origin=request(steps=[MethodStep("reducer", "total", produces=("rain",))]),
            run_context=RUN,
        )
    assert "rain" in str(summed.value) and "mm" in str(summed.value)

    flag = dataset(["rain", "flag"])
    facts = physical(kinds={"rain": "rate", "flag": "none"}, units={"rain": "mm/h", "flag": "1"})
    emit(artifact(tmp_path / "c.nc", flag, facts), origin=request(), run_context=RUN)


def test_the_relation_declaration_and_the_profile_give_the_kind_as_not_carried_and_exact():
    assert declare_relation().fields["quantity_kind"] == "exact"
    assert load_profile().fields["quantity_kind"].carried is False
    assert identity_map("grid")["quantity_kind"] is Disposition.UPDATE
