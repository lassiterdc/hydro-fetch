"""Cases of the rules for results that the builder's tests leave open."""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, emit
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.query.results import check_list, facts_of_files
from tests.query.test_results import REGISTRY, REGISTRY_FILE, RUN, aligned, check, facts, messages


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    monkeypatch.setattr(options, "REGISTRY_PATH", REGISTRY_FILE)


def test_two_series_without_a_common_station_are_refused():
    one = facts("one", product_class="time_series", stations=frozenset({"A"}))
    two = facts("two", product_class="time_series", stations=frozenset({"B"}))

    answer = check({"first": one, "second": two}, alignment=aligned(one))

    assert "two" in messages(answer) and "station" in messages(answer)


def test_a_refused_list_does_not_make_the_alignment_unused():
    reference = facts("reference")
    listed = check_list([facts("held", "level", "P1M")], aligned(reference), registry=REGISTRY)

    answer = check({"value": facts("rain")}, "wet_days", alignment=aligned(reference), further=listed)

    assert [item.where for item in answer.problems] == ["held"]


def test_a_finished_monthly_product_is_compared_by_calendar_months(tmp_path):
    months = np.array(["2026-01-01", "2026-02-01", "2026-03-01"], dtype="datetime64[ns]")
    data = xr.Dataset({"rain": (("time", "x"), np.ones((3, 2)))}, coords={"time": months, "x": [0.0, 1.0]})
    extent = {"valid_time": ["2026-01-01T00:00Z", "2026-03-01T00:00Z"]}
    physical = {
        "units": "mm",
        "quantity_kind": "amount",
        "timestep": "P1M",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": "interval_start",
    }
    orphan = tmp_path / "orphan.nc"
    data.to_netcdf(orphan)
    path = emit(
        Artifact(data, tmp_path / "monthly.nc", "grid", "netcdf", extent, extent, ["rain"], physical=physical),
        origin=FromParents([ParentArtifact(orphan)], [MethodStep("spatial_method", "nearest", produces=("rain",))], {}),
        run_context=RUN,
    )
    monthly = facts_of_files("monthly", [path])
    daily = facts("daily", days=(date(2026, 1, 1), date(2026, 3, 31)))

    answer = check({"first": daily, "second": monthly}, alignment=aligned(monthly))

    assert (monthly.first, monthly.days) == (datetime(2026, 1, 1), (date(2026, 1, 1), date(2026, 3, 31)))
    assert not answer.problems
    assert answer.products["first"][0].reduced
