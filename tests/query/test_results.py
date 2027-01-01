"""The facts of entries and finished products, and the rules for a result, without an alignment."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely
import xarray as xr

from hydro_fetch.failures import ConfigurationError, ProcessingError
from hydro_fetch.product import options
from hydro_fetch.product.emit import Artifact, FromParents, FromRequest, ParentArtifact, RunContext, emit
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.options import load_registry
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval
from hydro_fetch.query import region
from hydro_fetch.query.results import (
    Alignment,
    Facts,
    check_list,
    check_result,
    facts_of_entry,
    facts_of_files,
)

REGISTRY_FILE = Path(__file__).with_name("results_registry.yaml")
REGISTRY = load_registry(REGISTRY_FILE)
RUN = RunContext("abc123", "def456", {"host": "node-1"})
UNITS = {"rate": "mm/h", "amount": "mm", "level": "m"}
DAYS = (date(2026, 1, 1), date(2026, 1, 31))


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    monkeypatch.setattr(options, "REGISTRY_PATH", REGISTRY_FILE)


def facts(name: str, kind: str | None = "amount", step: str = "P1D", **changes: Any) -> Facts:
    values: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "time": "period",
        "unit": None if kind is None else UNITS[kind],
        "datum": None,
        "product_class": "grid",
        "timestep": step,
        "first": datetime(2026, 1, 1),
        "days": DAYS,
    }
    values.update(changes)
    return Facts(**values)


def aligned(to: Facts, reducer: str = "sum") -> Alignment:
    return Alignment(to, "nearest", reducer)


def check(products, option="difference", *, settings=None, alignment=None, further=()):
    return check_result(
        products,
        option,
        settings or {},
        ["whole_span"],
        0.9,
        further=further,
        alignment=alignment,
        registry=REGISTRY,
    )


def messages(answer) -> str:
    return "\n".join(f"{item.where}: {item.message}" for item in answer.problems)


def product(
    path: Path,
    kind: str,
    *,
    unit: str | None = None,
    step: str = "P1D",
    position: str = "interval_start",
    span: tuple[str, str] = ("2026-01-01T00:00Z", "2026-01-31T00:00Z"),
    datum: str | None = None,
    features: list[str] | None = None,
) -> Path:
    """Write a finished product made from a file without a record, so its history is incomplete."""
    orphan = path.with_name(f"orphan-{path.stem}.nc")
    data = xr.Dataset(
        {"rain": (("time", "x"), np.ones((3, 2)))},
        coords={"time": np.arange(3), "x": [0.0, 1.0]},
    )
    data.to_netcdf(orphan)
    physical = {
        "units": unit or UNITS[kind],
        "quantity_kind": kind,
        "timestep": step,
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": position,
    }
    if datum is not None:
        physical["datum"] = datum
    extent = {"valid_time": list(span)}
    return emit(
        Artifact(
            data,
            path,
            "time_series" if features else "grid",
            "zarr" if path.suffix == ".zarr" else "netcdf",
            extent,
            extent,
            ["rain"],
            physical=physical,
            extension={"feature_id": features, "feature_authority": "NOAA CO-OPS"} if features else {},
        ),
        origin=FromParents([ParentArtifact(orphan)], [MethodStep("spatial_method", "nearest", produces=("rain",))], {}),
        run_context=RUN,
    )


def finished(path: Path, kind: str, name: str | None = None, **changes: Any) -> Facts:
    return facts_of_files(name or path.stem, [product(path, kind, **changes)])


def edit_sidecar(path: Path, **changes: str | None) -> None:
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    root = next(item for item in document["@graph"] if item["@id"] == ROOT_ID)
    for key, value in changes.items():
        if value is None:
            del root[key]
        else:
            root[key] = value
    sidecar.write_text(json.dumps(document), encoding="utf-8")


def test_a_finished_product_states_its_facts_and_that_its_history_is_incomplete(tmp_path):
    found = finished(tmp_path / "rain.nc", "amount", step="PT1H")

    assert (found.kind, found.time, found.unit, found.datum) == ("amount", "period", "mm", None)
    assert (found.product_class, found.timestep) == ("grid", "PT1H")
    assert found.first == datetime(2026, 1, 1)
    assert found.days == (date(2026, 1, 1), date(2026, 1, 31))
    assert not found.complete


def test_a_product_made_from_a_dataset_has_a_complete_history(tmp_path):
    data = xr.Dataset({"rain": (("time", "x"), np.ones((3, 2)))}, coords={"time": np.arange(3), "x": [0.0, 1.0]})
    extent = {"valid_time": ["2026-01-01T00:00Z", "2026-01-02T00:00Z"]}
    physical = {
        "units": "mm",
        "quantity_kind": "amount",
        "timestep": "P1D",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": "interval_start",
    }
    retrieval = Retrieval(
        "https://example.org/u", "2026-02-02T00:00:00Z", 1, "0" * 64, "gauges", "u", ("2026-01-01",) * 2, "a", "m"
    )
    path = emit(
        Artifact(data, tmp_path / "whole.nc", "grid", "netcdf", extent, extent, ["rain"], physical=physical),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [retrieval], (), {}, {}),
        run_context=RUN,
    )

    assert facts_of_files("whole", [path]).complete


def test_the_stamps_at_the_end_move_the_first_period_back_one_step(tmp_path):
    found = finished(
        tmp_path / "end.nc",
        "rate",
        step="PT1H",
        position="interval_end",
        span=("2026-01-01T01:00Z", "2026-01-02T00:00Z"),
    )

    assert found.first == datetime(2026, 1, 1)


def test_no_values_are_read(tmp_path):
    path = product(tmp_path / "sealed.zarr", "amount")
    chunks = [item for item in (path / "rain" / "c").rglob("*") if item.is_file()]
    assert chunks
    for item in chunks:
        item.write_bytes(b"not a chunk")

    found = facts_of_files("sealed", [path])

    assert not check({"value": found}, "wet_days").problems


def test_two_products_in_metres_without_a_history_are_told_apart(tmp_path):
    depth = finished(tmp_path / "depth.nc", "amount", unit="m")
    level = finished(tmp_path / "level.nc", "level")

    answer = check({"first": depth, "second": level}, alignment=aligned(depth))

    assert "level: its kind differs" in messages(answer)
    assert answer.incomplete == ("depth", "level")


def test_a_file_without_a_record_is_refused_by_name(tmp_path):
    path = tmp_path / "bare.nc"
    xr.Dataset({"rain": ("x", np.ones(2))}).to_netcdf(path)

    with pytest.raises(ConfigurationError, match="bare.*no record"):
        facts_of_files("bare", [path])


def test_a_result_is_refused_as_no_product(tmp_path):
    path = tmp_path / "out.nc"
    xr.Dataset({"rain": ("x", np.ones(2)), "hf_result": ((), True)}).to_netcdf(path)

    with pytest.raises(ConfigurationError, match="out.*result"):
        facts_of_files("out", [path])


def test_an_unreadable_record_is_a_processing_error_that_names_the_product(tmp_path):
    path = product(tmp_path / "torn.nc", "amount")
    path.with_name(path.name + SIDECAR_SUFFIX).write_text("{", encoding="utf-8")

    with pytest.raises(ProcessingError, match="torn"):
        facts_of_files("torn", [path])


def test_a_record_without_a_kind_is_refused_and_not_guessed(tmp_path):
    path = product(tmp_path / "mute.nc", "amount")
    edit_sidecar(path, quantity_kind=None)

    found = facts_of_files("mute", [path])
    answer = check({"value": found}, "wet_days")

    assert found.kind is None
    assert "mute" in messages(answer) and "kind" in messages(answer)


@pytest.mark.parametrize(
    ("changes", "word"),
    [
        ({"unit": "in"}, "unit"),
        ({"kind": "rate", "unit": "mm"}, "kind"),
        ({"datum": "NAVD88"}, "datum"),
        ({"time": "instant"}, "instant"),
        ({"product_class": "time_series"}, "product class"),
    ],
)
def test_a_difference_between_two_products_names_the_product(changes, word):
    first = facts("first_one")
    second = facts("second_one", **changes)

    answer = check({"first": first, "second": second}, alignment=aligned(first))

    assert "second_one" in messages(answer) and word in messages(answer)


def test_a_listed_series_without_a_compared_station_is_refused():
    one = facts("one", product_class="time_series", stations=frozenset({"A"}))
    two = facts("two", product_class="time_series", stations=frozenset({"A", "B"}))
    near = facts("near", product_class="time_series", stations=frozenset({"B", "C"}))
    far = facts("far", product_class="time_series", stations=frozenset({"Z"}))

    answer = check({"first": one, "second": two}, alignment=aligned(one), further=[near, far])

    assert [item.where for item in answer.problems] == ["far"]
    assert "stations" in answer.problems[0].message


def test_a_finished_series_states_its_stations(tmp_path):
    found = finished(tmp_path / "gauge.nc", "amount", features=["A", "B"])

    assert found.product_class == "time_series"
    assert found.stations == {"A", "B"}


def test_a_list_is_checked_once_and_used_for_two_pairs():
    reference = facts("reference")
    listed = check_list([facts("listed", "rate", "PT1H")], aligned(reference, "sum"), registry=REGISTRY)

    assert not listed.problems
    assert [(item.kind, item.unit, item.reduced) for item in listed.further] == [("amount", "mm", True)]
    for pair in ("left", "right"):
        first, second = facts(f"{pair}_a"), facts(f"{pair}_b")
        answer = check({"first": first, "second": second}, alignment=aligned(reference), further=listed)
        assert not answer.problems
        assert answer.further == listed.further


def test_the_problems_of_a_checked_list_stay_in_the_answer():
    reference = facts("reference")
    listed = check_list([facts("wrong", "rate", "PT1H")], aligned(reference, "mean"), registry=REGISTRY)

    answer = check({"first": facts("a"), "second": facts("b")}, alignment=aligned(reference), further=listed)

    assert "wrong" in messages(answer)


@pytest.mark.parametrize("option", ["absent", "nearest"])
def test_an_option_that_gives_no_result_is_refused(option):
    answer = check({"value": facts("a")}, option)

    assert [item.where for item in answer.problems] == ["option"]


@pytest.mark.parametrize(
    ("settings", "word"),
    [({}, "missing"), ({"threshold": 1, "other": 2}, "unknown setting")],
)
def test_a_wrong_setting_is_named(settings, word):
    answer = check({"value": facts("a")}, "on_grid", settings=settings)

    assert word in messages(answer)


@pytest.mark.parametrize(
    ("products", "words"),
    [
        ({"value": [facts("a"), facts("b")]}, "takes one"),
        ({}, "received 0"),
    ],
)
def test_the_number_of_products_in_a_role_is_checked(products, words):
    answer = check(products, "wet_days", alignment=aligned(facts("a")) if products else None)

    assert words in messages(answer)


def test_wet_days_of_a_level_with_a_datum_are_refused_and_of_rain_accepted():
    level = facts("stage", "level", datum="NAVD88")

    assert "datum" in messages(check({"value": level}, "wet_days"))
    assert not check({"value": facts("rain")}, "wet_days").problems


def test_a_product_that_only_gives_the_grid_is_not_asked_for_its_kind():
    grid = facts("grid", None)

    answer = check({"value": facts("rain"), "grid": grid}, "on_grid", settings={"threshold": 1})

    assert not answer.problems
    assert answer.products["grid"] == (grid,)


def test_an_alignment_is_needed_for_two_and_unused_for_one():
    first, second = facts("a"), facts("b")

    assert "needed" in messages(check({"first": first, "second": second}))
    assert "unused" in messages(check({"value": first}, "wet_days", alignment=aligned(first)))
    unused = check({"value": first}, "wet_days", alignment=aligned(first)).problems
    assert [item.value for item in unused if "unused" in item.message] == [{"method": "nearest", "reducer": "sum"}]


@pytest.mark.parametrize("part", ["to", "method", "reducer"])
def test_an_alignment_that_leaves_one_of_three_out_is_refused(part):
    first = facts("a")
    given = {"to": first, "method": "nearest", "reducer": "sum", part: None}

    answer = check({"first": first, "second": facts("b")}, alignment=Alignment(**given))

    assert [item.where for item in answer.problems] == [f"alignment.{part}"]


def test_an_entry_gives_the_facts_its_registry_and_steps_give():
    products = {
        "stage": {
            "quantity": "stage",
            "datasets": ["gauges"],
            "class": "time_series",
            "timestep": "PT6M",
            "datum": "NAVD88",
            "stations": [{"agency": "noaa_coops", "id": "8638610"}],
            "steps": [],
        },
        "daily": {
            "quantity": "stage",
            "input": "stage",
            "class": "time_series",
            "timestep": "P1D",
            "steps": [{"decision": "temporal_reducer", "option": "mean"}],
        },
    }

    found = facts_of_entry("daily", products, DAYS, registry=REGISTRY)

    assert (found.kind, found.time, found.unit, found.datum) == ("level", "period", "m", "NAVD88")
    assert found.stations == {"8638610"}
    assert found.first == datetime(2026, 1, 1)
    assert found.complete


def test_an_entry_of_months_begins_with_its_first_month():
    products = {
        "monthly": {"quantity": "rain", "datasets": ["gauges"], "class": "grid", "timestep": "P1M", "steps": []}
    }

    found = facts_of_entry("monthly", products, (date(2026, 1, 15), date(2026, 3, 31)), registry=REGISTRY)

    assert found.first == datetime(2026, 1, 1)
    assert (found.kind, found.unit) == ("amount", "mm")


@pytest.mark.parametrize("zone", ["+00:00", "+02:00"])
def test_a_stamp_without_a_zone_is_utc_whatever_clock_the_file_states(tmp_path, zone):
    path = product(tmp_path / "clock.nc", "amount", span=("2026-01-01T00:00", "2026-01-31T00:00"))
    edit_sidecar(path, timezone=json.dumps(zone))

    assert facts_of_files("clock", [path]).first.hour == 0


def test_a_named_time_zone_is_refused_by_name(tmp_path):
    path = product(tmp_path / "local.nc", "amount")
    edit_sidecar(path, timezone=json.dumps("America/New_York"))

    with pytest.raises(ConfigurationError, match="local.*time zone"):
        facts_of_files("local", [path])


def test_the_cells_of_a_shape_are_the_same_in_blocks(monkeypatch):
    grid = Grid("EPSG:4326", (0.0, 10.0), (0.0, 10.0), 10, 10)
    shape = shapely.Polygon([(0.5, 0.5), (9.5, 0.5), (0.5, 9.5)])
    whole = region._cells_sharing_ground(shape, grid)
    monkeypatch.setattr(region, "_CELL_BLOCK", 7)

    for together, blocked in zip(whole, region._cells_sharing_ground(shape, grid), strict=True):
        assert together.tolist() == blocked.tolist()
