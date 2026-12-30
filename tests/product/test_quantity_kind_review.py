"""Reviewer tests: the kind is followed along each variable's own path."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options
from hydro_fetch.product.emit import Artifact, EmitError, FromParents, FromRequest, ParentArtifact, emit
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX
from tests.delivery import products
from tests.product.test_quantity_kind import (
    RUN,
    artifact,
    dataset,
    fields_of,
    registry,  # noqa: F401 - the autouse fixture that installs the made-up registry
    request,
)


def facts(kinds: dict[str, str], units: dict[str, str]) -> dict[str, Any]:
    return {
        "units": units,
        "quantity_kind": kinds,
        "timestep": "PT1H",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": "interval_start",
    }


def two_steps():
    return [
        MethodStep("reducer", "total", produces=("rain",)),
        MethodStep("reducer", "smooth", produces=("stage",)),
    ]


def test_a_second_step_reads_the_variable_of_the_same_name_not_the_first_steps_output(tmp_path):
    given = facts({"rain": "amount", "stage": "level"}, {"rain": "mm", "stage": "m"})
    path = emit(
        artifact(tmp_path / "a.nc", dataset(["rain", "stage"]), given),
        origin=request(steps=two_steps()),
        run_context=RUN,
    )
    assert fields_of(path)["quantity_kind"] == {"rain": "amount", "stage": "level"}


def test_a_second_step_does_not_give_the_first_steps_kind_to_another_variable(tmp_path):
    wrong = facts({"rain": "amount", "stage": "amount"}, {"rain": "mm", "stage": "mm"})
    with pytest.raises(EmitError, match="stage"):
        emit(
            artifact(tmp_path / "b.nc", dataset(["rain", "stage"]), wrong),
            origin=request(steps=two_steps()),
            run_context=RUN,
        )
    assert list(tmp_path.iterdir()) == []


def test_a_flag_that_passes_through_a_step_stays_a_flag(tmp_path):
    data = dataset(["rain", "flag"])
    given = facts({"rain": "rate", "flag": "none"}, {"rain": "mm/h", "flag": "1"})
    source = emit(artifact(tmp_path / "a.nc", data, given), origin=request(), run_context=RUN)
    step = MethodStep("reducer", "smooth", produces=("rain", "flag"))
    child = emit(
        artifact(tmp_path / "b.nc", data, given),
        origin=FromParents([ParentArtifact(source)], [step], {}),
        run_context=RUN,
    )
    assert fields_of(child)["quantity_kind"] == {"rain": "rate", "flag": "none"}


def test_a_delivery_that_shortens_one_name_onto_another_keeps_each_variables_kind(tmp_path, monkeypatch):
    """`rain_mm-observed` becomes `rain_mm-` while the variable `rain_mm-` becomes `rain_mm1`."""
    monkeypatch.setattr(options, "REGISTRY_PATH", products.write_registry(tmp_path))
    stamps = pd.date_range("2024-01-01 00:00", periods=3, freq="h")
    data = xr.Dataset(
        {name: (("time", "feature"), np.ones((3, 1))) for name in ("rain_mm-observed", "rain_mm-")},
        coords={
            "time": stamps,
            "feature": ["A"],
            "longitude": ("feature", [-84.5]),
            "latitude": ("feature", [30.5]),
        },
    )
    span = {"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}
    source = emit(
        Artifact(
            data,
            tmp_path / "source.nc",
            "time_series",
            "netcdf",
            span,
            span,
            ["rain_mm-observed", "rain_mm-"],
            physical=facts(
                {"rain_mm-observed": "level", "rain_mm-": "amount"},
                {"rain_mm-observed": "m", "rain_mm-": "mm"},
            ),
            extension={"feature_id": ["A"], "feature_authority": "NOAA CO-OPS"},
        ),
        origin=FromRequest(
            SourceEntry(products.DATASET, "1", "observed"),
            [products.RETRIEVAL],
            lost_days={},
            quantities={"rain_mm-observed": "water_level", "rain_mm-": "rain"},
        ),
        run_context=RUN,
    )
    target = tmp_path / "out.shapefile"
    deliver(source, "shapefile", target, {"units": "ft", "clock": "UTC"}, run_context=RUN)
    recorded = json.loads(Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8"))["@graph"]
    root = next(entity for entity in recorded if entity["@id"] == ROOT_ID)
    assert json.loads(root["quantity_kind"]) == {"rain_mm-": "level", "rain_mm1": "amount"}


def test_a_uses_source_that_names_no_variable_does_not_turn_a_sum_of_rain_into_a_flag(tmp_path):
    """The retrieval holds `rain` alone, and `uses` misspells it."""
    step = MethodStep("reducer", "total", produces=("rain",), uses={"rain": {"input": "rian"}})
    given = facts({"rain": "none"}, {"rain": "1"})
    with pytest.raises(EmitError, match="rian"):
        emit(
            artifact(tmp_path / "a.nc", dataset(["rain"]), given),
            origin=request(steps=[step]),
            run_context=RUN,
        )
    assert list(tmp_path.iterdir()) == []
