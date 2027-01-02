"""Reviewer checks of the record facts: the store reader and the lost days of a delivery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import xarray as xr
import yaml

from hydro_fetch.delivery.deliver import DeliveryError, deliver
from hydro_fetch.product import options
from hydro_fetch.product.container import FIELD_PREFIX
from hydro_fetch.product.emit import FromParents, ParentArtifact, emit
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID, SIDECAR_SUFFIX
from hydro_fetch.product.relation import declare_relation
from tests.delivery import products

from . import stores
from .test_record_facts import artifact


def test_the_file_of_a_listed_day_is_not_needed_for_a_dataset_of_any_name():
    store = stores.make_store(dataset="radar", listed=("2026-07-12",), absent=("2026-07-12.nc",))
    request = stores.Request(
        days=("2026-07-01", "2026-07-31"),
        lost_days={"radar": ("2026-07-12",)},
        files=stores.july_files(dataset="radar"),
    )
    assert stores.serves(store, request, declare_relation())


def test_a_delivery_leaves_out_a_lost_day_that_lies_outside_its_span(tmp_path, monkeypatch):
    folder = tmp_path / "registry"
    folder.mkdir()
    registry = products.write_registry(folder)
    document = yaml.safe_load(Path(registry).read_text(encoding="utf-8"))
    ahead = dict(document["decisions"]["delivery_units"]["options"]["linear"])
    ahead["margins"] = {"input": {"cells": 0, "days_before": 0, "days_after": 1}}
    ahead.pop("settings")
    document["decisions"]["delivery_units"]["options"]["ahead"] = ahead
    Path(registry).write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", registry)

    source = products.source(tmp_path / "source.nc")
    stamps = ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]
    data = artifact(
        tmp_path / "ahead.nc",
        product_class="time_series",
        variables=("water",),
        physical={
            "units": "m",
            "quantity_kind": "level",
            "timestep": "PT1H",
            "timezone": "UTC",
            "crs": "EPSG:4326",
            "datum": "NAVD88",
            "time_stamp_position": "instantaneous",
        },
        extent={"valid_time": stamps},
    )
    data.data.coords["time"] = ["2024-01-01T00:00", "2024-01-01T01:00", "2024-01-01T02:00"]
    data.data.coords["time"] = data.data["time"].astype("datetime64[ns]")
    step = MethodStep("delivery_units", "ahead", produces=("water",))
    parent = emit(
        data,
        origin=FromParents([ParentArtifact(source)], [step], {"gauge": ["2024-01-02"]}),
        run_context=products.RUN,
    )

    target = tmp_path / "out"
    settings = {
        "units": "m",
        "clock": "UTC",
        "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"],
        "use": "water_level",
        "vertical_datum": "NAVD88",
    }
    deliver(parent, "swmm_time_series", target, settings, run_context=products.RUN)
    text = Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    root = next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)
    assert json.loads(root["lost_days"]) == []


def test_a_delivery_of_a_product_of_profile_2_0_is_refused_naming_both_versions(tmp_path, monkeypatch):
    folder = tmp_path / "registry"
    folder.mkdir()
    monkeypatch.setattr(options, "REGISTRY_PATH", products.write_registry(folder))
    source = products.source(tmp_path / "source.nc")
    with xr.open_dataset(source) as opened:
        old = opened.load().drop_vars(f"{FIELD_PREFIX}lost_days")
    old.to_netcdf(source)
    sidecar = Path(str(source) + SIDECAR_SUFFIX)
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    for entity in document["@graph"]:
        if entity["@id"].startswith(PROFILE_URI + "/"):
            entity["version"] = "2.0"
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    settings = {
        "units": "m",
        "clock": "UTC",
        "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"],
        "use": "water_level",
        "vertical_datum": "NAVD88",
    }
    with pytest.raises(DeliveryError) as refused:
        deliver(source, "swmm_time_series", tmp_path / "out", settings, run_context=products.RUN)
    message = str(refused.value)
    assert "2.0" in message and "3.2" in message
