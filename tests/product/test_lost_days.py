"""The days a product accepts as lost: the recorded field, its checks and the relation declaration."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options
from hydro_fetch.product.emit import FromParents, FromRequest, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX
from hydro_fetch.product.relation import declare_relation
from tests.delivery import products

from . import stores
from .test_record_facts import (  # noqa: F401
    AHEAD,
    RUN,
    artifact,
    fields_of,
    parents,
    registry,
    request,
    retrieval,
    running_libraries,
    sidecar_field,
)

JULY = {"valid_time": ["2026-07-01T00:00:00Z", "2026-07-31T23:59:00Z"]}
JULY_END = {"valid_time": ["2026-07-01T00:00:02Z", "2026-08-01T00:00:00Z"]}
JULY_DAYS = ("2026-07-01", "2026-07-31")


def physical(*, position: str = "interval_start", timestep: str = "PT1H") -> dict[str, str]:
    return {
        "units": "mm",
        "quantity_kind": "amount",
        "timestep": timestep,
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": position,
    }


def july_artifact(path, **kwargs):
    return artifact(path, extent=JULY, **kwargs)


def july_file():
    return retrieval("day.nc", days=("2026-07-01", "2026-07-01"))


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_product_reads_back_the_lost_days_of_each_dataset(tmp_path, format):
    origin = FromRequest(
        SourceEntry("gauges", "1", "observed"),
        [july_file()],
        lost_days={"gauges": ["2026-07-12"], "radar": ["2026-07-13"]},
    )
    path = emit(july_artifact(tmp_path / f"a.{format}", format=format), origin=origin, run_context=RUN)
    expected = [
        {"dataset": "gauges", "day": "2026-07-12"},
        {"dataset": "radar", "day": "2026-07-13"},
    ]
    assert sidecar_field(path, "lost_days") == expected
    path.with_name(path.name + SIDECAR_SUFFIX).unlink()
    assert fields_of(path)["lost_days"] == expected


def test_the_order_of_days_and_datasets_does_not_change_the_record_bytes(tmp_path):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    first = {"gauges": ["2026-07-12", "2026-07-01"], "radar": ["2026-07-13"]}
    second = {"radar": ["2026-07-13"], "gauges": ["2026-07-01", "2026-07-12"]}
    one = emit(
        july_artifact(tmp_path / "one" / "a.nc"),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [july_file()], lost_days=first),
        run_context=RUN,
    )
    two = emit(
        july_artifact(tmp_path / "two" / "a.nc"),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [july_file()], lost_days=second),
        run_context=RUN,
    )
    assert fields_of(one)["lost_days"] == fields_of(two)["lost_days"]
    assert _in_band(one) == _in_band(two)


def _in_band(path) -> bytes:
    from hydro_fetch.product.container import RECORD_NAME, open_artifact

    with open_artifact(path, decode=False) as opened:
        return opened[RECORD_NAME].values.item().encode("utf-8")


def test_the_order_of_parents_does_not_change_the_record_bytes(tmp_path):
    day = "2026-07-01"
    parent = emit(
        july_artifact(tmp_path / "parent.nc"),
        origin=request(retrievals=(retrieval("day.nc", days=(day, day)),), lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    one = emit(
        july_artifact(tmp_path / "one" / "child.nc", physical={"quantity_kind": "amount"}),
        origin=parents(parent, parent, lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    two = emit(
        july_artifact(tmp_path / "two" / "child.nc", physical={"quantity_kind": "amount"}),
        origin=parents(parent, parent, lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    assert _in_band(one) == _in_band(two)


def test_a_write_without_the_statement_is_refused_and_an_empty_one_is_recorded_as_empty(tmp_path):
    with pytest.raises(Exception, match="lost_days"):
        emit(
            july_artifact(tmp_path / "refused.nc"),
            origin=FromRequest(SourceEntry("gauges", "1", "observed"), [july_file()]),
            run_context=RUN,
        )
    assert list(tmp_path.iterdir()) == []

    with pytest.raises(Exception, match="lost_days"):
        emit(
            july_artifact(tmp_path / "no-parent.nc"),
            origin=FromParents([], lost_days=None),
            run_context=RUN,
        )

    empty = emit(
        july_artifact(tmp_path / "empty.nc"),
        origin=FromRequest(SourceEntry("gauges", "1", "observed"), [july_file()], lost_days={}),
        run_context=RUN,
    )
    assert fields_of(empty)["lost_days"] == []

    empty_lists = emit(
        july_artifact(tmp_path / "lists.nc"),
        origin=FromRequest(
            SourceEntry("gauges", "1", "observed"), [july_file()], lost_days={"gauges": [], "radar": []}
        ),
        run_context=RUN,
    )
    assert fields_of(empty_lists)["lost_days"] == []


def test_a_month_made_from_its_daily_products_states_a_day_none_of_them_covers(tmp_path):
    daily = []
    for day in days_between("2026-07-01", "2026-07-31"):
        if day == "2026-07-12":
            continue
        span = {"valid_time": [f"{day}T00:00:00Z", f"{day}T23:59:59Z"]}
        path = emit(
            artifact(tmp_path / f"{day}.nc", extent=span),
            origin=request(retrievals=(retrieval(f"{day}.nc", days=(day, day)),), lost_days={}),
            run_context=RUN,
        )
        daily.append(path)
    assert len(daily) == 30
    month = emit(
        july_artifact(tmp_path / "july.nc", physical={"quantity_kind": "amount"}),
        origin=parents(*daily, lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    assert fields_of(month)["lost_days"] == [{"dataset": "gauges", "day": "2026-07-12"}]


def days_between(first: str, last: str) -> list[str]:
    return [stamp.date().isoformat() for stamp in pd.date_range(first, last, freq="D")]


def test_a_day_a_parent_lists_must_be_stated(tmp_path):
    parent = emit(
        july_artifact(tmp_path / "parent.nc"),
        origin=request(retrievals=(july_file(),), lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    with pytest.raises(Exception) as refused:
        emit(
            july_artifact(tmp_path / "refused.nc", physical={"quantity_kind": "amount"}),
            origin=parents(parent),
            run_context=RUN,
        )
    message = str(refused.value)
    assert "gauges" in message and "2026-07-12" in message
    assert not (tmp_path / "refused.nc").exists()

    child = emit(
        july_artifact(tmp_path / "child.nc", physical={"quantity_kind": "amount"}),
        origin=parents(parent, lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    assert fields_of(child)["lost_days"] == [{"dataset": "gauges", "day": "2026-07-12"}]


def test_a_day_a_parent_covers_without_listing_must_not_be_stated(tmp_path):
    without = emit(
        july_artifact(tmp_path / "without.nc"),
        origin=request(retrievals=(july_file(),)),
        run_context=RUN,
    )
    with pytest.raises(Exception) as refused:
        emit(
            july_artifact(tmp_path / "refused.nc", physical={"quantity_kind": "amount"}),
            origin=parents(without, lost_days={"gauges": ["2026-07-12"]}),
            run_context=RUN,
        )
    message = str(refused.value)
    assert "gauges" in message and "2026-07-12" in message

    with_list = emit(
        july_artifact(tmp_path / "with.nc"),
        origin=request(retrievals=(july_file(),), lost_days={"gauges": ["2026-07-12"]}),
        run_context=RUN,
    )
    with pytest.raises(Exception) as refused:
        emit(
            july_artifact(tmp_path / "both.nc", physical={"quantity_kind": "amount"}),
            origin=parents(without, with_list, lost_days={"gauges": ["2026-07-12"]}),
            run_context=RUN,
        )
    assert "2026-07-12" in str(refused.value)


def test_a_stated_day_outside_the_days_read_is_refused_for_both_origins(tmp_path):
    with pytest.raises(Exception) as refused:
        emit(
            july_artifact(tmp_path / "refused.nc"),
            origin=request(retrievals=(july_file(),), lost_days={"gauges": ["2026-08-01"]}),
            run_context=RUN,
        )
    message = str(refused.value)
    assert "gauges" in message and "2026-08-01" in message

    # The last period of 31 July lies in the file of 1 August when stamps end the interval,
    # and 1 August lies outside the days read.
    with pytest.raises(Exception) as refused:
        emit(
            artifact(
                tmp_path / "ending.nc", extent=JULY_END, physical=physical(position="interval_end", timestep="PT2M")
            ),
            origin=request(retrievals=(july_file(),), lost_days={"gauges": ["2026-08-01"]}),
            run_context=RUN,
        )
    assert "gauges" in str(refused.value) and "2026-08-01" in str(refused.value)

    parent = emit(july_artifact(tmp_path / "parent.nc"), origin=request(retrievals=(july_file(),)), run_context=RUN)
    with pytest.raises(Exception) as refused:
        emit(
            artifact(tmp_path / "child.nc", extent=JULY, physical={"quantity_kind": "amount"}),
            origin=parents(parent, lost_days={"gauges": ["2026-08-01"]}),
            run_context=RUN,
        )
    assert "gauges" in str(refused.value) and "2026-08-01" in str(refused.value)


def test_the_days_read_are_widened_by_the_steps_of_this_write(tmp_path):
    one_day = {"valid_time": ["2026-07-01T00:00:00Z", "2026-07-01T23:59:59Z"]}
    path = emit(
        artifact(tmp_path / "ahead.nc", extent=one_day),
        origin=FromRequest(
            SourceEntry("gauges", "1", "observed"),
            [july_file()],
            (AHEAD,),
            {"gauges": ["2026-07-02"]},
        ),
        run_context=RUN,
    )
    assert fields_of(path)["lost_days"] == [{"dataset": "gauges", "day": "2026-07-02"}]

    with pytest.raises(Exception) as refused:
        emit(
            artifact(tmp_path / "too-far.nc", extent=one_day),
            origin=FromRequest(
                SourceEntry("gauges", "1", "observed"),
                [july_file()],
                (AHEAD,),
                {"gauges": ["2026-07-03"]},
            ),
            run_context=RUN,
        )
    assert "2026-07-03" in str(refused.value)


# The relation declaration and the fixtures kept for the tests of query.


def test_the_file_of_a_listed_day_is_needed_only_for_stamps_at_the_end():
    declared = declare_relation()
    request = stores.Request(
        days=JULY_DAYS,
        lost_days={"gauges": ("2026-07-12",)},
        files=stores.july_files(),
    )
    assert stores.serves(stores.july_with_twelve_listed("interval_start"), request, declared)
    assert not stores.serves(stores.july_with_twelve_listed("interval_end"), request, declared)
    assert stores.serves(
        stores.july_with_twelve_listed("interval_end", also_eleven=True), request_with_eleven(request), declared
    )


def request_with_eleven(request: stores.Request) -> stores.Request:
    return replace(request, lost_days={"gauges": ("2026-07-11", "2026-07-12")})


def test_without_the_file_rule_the_declaration_does_not_decide():
    declared = declare_relation()
    request = stores.Request(
        days=JULY_DAYS,
        lost_days={"gauges": ("2026-07-12",)},
        files=stores.july_files(),
    )
    loose = replace(declared, lost_day_files={**declared.lost_day_files, "interval_end": None})
    assert stores.serves(stores.july_with_twelve_listed("interval_end"), request, loose)


def test_a_july_store_with_august_listed_does_not_hold_august_and_needs_the_august_file():
    declared = declare_relation()
    store = stores.july_with_august_listed()
    assert ("gauges", "2026-08-01") not in store.lost_days
    assert store.lost_days == ()
    july = stores.Request(days=JULY_DAYS, lost_days={"gauges": ("2026-08-01",)}, files=stores.july_files())
    assert stores.serves(store, july, declared)
    with_august_file = replace(july, files=stores.july_files(extra=("2026-08-01.nc",)))
    assert not stores.serves(store, with_august_file, declared)


def test_the_scope_compares_lost_days_over_the_requested_days_only():
    declared = declare_relation()
    store = stores.july_with_twelve_listed("interval_start")
    july = stores.Request(
        days=JULY_DAYS,
        lost_days={"gauges": ("2026-07-12",)},
        files=stores.july_files(),
    )
    assert stores.serves(store, july, declared)
    with_august = replace(july, lost_days={"gauges": ("2026-07-12", "2026-08-15")})
    assert stores.serves(store, with_august, declared)

    without_scope = replace(
        declared, scopes={name: value for name, value in declared.scopes.items() if name != "lost_days"}
    )
    assert not stores.serves(store, with_august, without_scope)

    assert not stores.serves(store, replace(july, lost_days={}), declared)
    assert not stores.serves(stores.make_store(absent=("2026-07-12.nc",)), july, declared)


# A delivery carries the lost days of its product that lie in its span.


def test_a_delivery_carries_the_lost_days_of_its_product_that_lie_in_its_span(tmp_path, monkeypatch):
    folder = tmp_path / "registry"
    folder.mkdir()
    monkeypatch.setattr(options, "REGISTRY_PATH", products.write_registry(folder))
    source = products.source(tmp_path / "source.nc", lost_days={"gauge": ["2024-01-01"]})
    settings = {
        "units": "m",
        "clock": "UTC",
        "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"],
        "use": "water_level",
        "vertical_datum": "NAVD88",
    }
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, settings, run_context=products.RUN)
    text = Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    root = next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)
    assert json.loads(root["lost_days"]) == [{"dataset": "gauge", "day": "2024-01-01"}]
