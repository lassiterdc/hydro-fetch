"""Reviewer's cases: listed days across parents, readings and lazy months; a year through `query`."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from hydro_fetch.query.request import resolve_request
from hydro_fetch.query.span import CoverageFile, DayState
from hydro_fetch.resampling.aggregate import aggregate
from tests.query.test_request import entry, fetch, listing, project
from tests.resampling import products
from tests.resampling.products import RUN, product, reading_of, reduce, register, requested, stamps
from tests.resampling.test_calendar import AREA, make, read, registry, total  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def run(parents, steps, target, first, last, lost, memory=8000, format="netcdf"):
    return aggregate(
        parents,
        steps,
        target,
        format=format,
        days=(first, last),
        requested_extent=requested((first, last)),
        lost_days=lost,
        run_context=RUN,
        memory=memory,
    )


def hours(monkeypatch, path, dataset, first, stop, lost, position="interval_start"):
    """Write hourly 1s whose record lists `lost`, as retrieval does for a listed day it holds."""
    write = products.FromRequest
    monkeypatch.setattr(
        products, "FromRequest", lambda source, got, steps, _: write(source, got, steps, {dataset: [lost]})
    )
    times = stamps(f"{first}T00:00", f"{stop}T00:00", 60)
    return product(path, dataset, times, np.ones((times.size, 1, 1)), "PT1H", position=position)


@pytest.mark.parametrize(("option", "total_mm"), [("from_stamp", 720), ("to_stamp", 720)])
def test_a_listed_day_of_readings_is_counted_by_the_period_each_reading_gets(tmp_path, monkeypatch, option, total_mm):
    register(tmp_path, monkeypatch)
    # One day more, so that `to_stamp` has the reading that closes July.
    parent = hours(monkeypatch, tmp_path / "in.nc", "sensor", "2024-07-01", "2024-08-02", "2024-07-12", "instantaneous")
    out = run(
        [parent],
        [reading_of(option), reduce("sum", "P1M")],
        tmp_path / "out.nc",
        date(2024, 7, 1),
        date(2024, 7, 31),
        {"sensor": ["2024-07-12"]},
    )
    assert read(out, "spot").ravel().tolist() == [total_mm]
    assert read(out, "spot_time_share").ravel().tolist() == [pytest.approx(30 / 31)]


def test_lazy_months_in_zarr_drop_only_the_listed_day(tmp_path, monkeypatch):
    register(tmp_path, monkeypatch)
    parent = hours(monkeypatch, tmp_path / "in.nc", "radar", "2024-01-01", "2024-04-01", "2024-02-29")
    out = run(
        [parent],
        [reduce("sum", "P1M")],
        tmp_path / "out.zarr",
        date(2024, 1, 1),
        date(2024, 3, 31),
        {"radar": ["2024-02-29"]},
        memory=0,
        format="zarr",
    )
    assert read(out).ravel().tolist() == [744, 672, 744]
    assert read(out, "rain_time_share").ravel().tolist() == pytest.approx([1, 28 / 29, 1])


def test_a_request_for_one_day_gives_its_year_without_the_listed_day(tmp_path, registry):  # noqa: F811
    settings = {"timestep": "P1Y", "smallest_share": 0.9}
    rain = entry(
        **{"class": "grid", "datasets": ["radar"], "timestep": "P1Y"},
        steps=[{"decision": "temporal_reducer", "option": "sum", "settings": settings}],
    )
    data = fetch(
        time={"first": "2023-07-15", "last": "2023-07-15"},
        products={"rain": rain},
        lost_days=[{"dataset": "radar", "day": "2023-07-12"}],
    )
    loaded = project(tmp_path, data, registry, points=((0.5, 0.5),))
    lost = date(2023, 7, 12)
    base = listing(
        "radar",
        first=date(2023, 1, 1),
        last=date(2023, 12, 31),
        published_to=date(2023, 12, 31),
        states={lost: DayState.not_published},
    )
    found = [
        CoverageFile(name=f"{day}.nc", days=[day], area=AREA, mark="v1")
        for day, state in base.days.items()
        if state is DayState.published
    ]
    published = base.model_copy(update={"files": found})
    request = resolve_request(loaded, [published], registry=registry)
    assert request.document["products"]["entries"]["rain"]["days"]["covered"] == ["2023-01-01", "2023-12-31"]
    store = make(tmp_path / "made", request)
    assert total(store) == (24 * 364, pytest.approx(364 / 365))
