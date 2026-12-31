"""Review cases of the resolved request: narrowing with a listed closing day, full domains and long time steps."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import first_part
from hydro_fetch.query.span import DayState

from .test_request import HERE, entry, fetch, listing, products, project, resolve, step

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def test_narrowing_to_the_saved_span_keeps_a_listed_closing_day_a_consumer_needs(tmp_path: Path):
    """`later` reads `rain` a day ahead, so the file that closes 13 June is that of the listed 14 June."""
    data = fetch(
        products={
            "rain": entry(datasets=["gauges"]),
            "later": {
                "quantity": "rain",
                "input": "rain",
                "class": "rainfall",
                "timestep": "PT1H",
                "steps": [step("ahead")],
            },
        },
        lost_days=[{"dataset": "gauges", "day": "2024-06-14"}],
    )
    wide = resolve(tmp_path, data, listing("gauges", states={date(2024, 6, 14): DayState.not_published}))
    assert products(wide, "later")["days"]["not_published"] == []

    same = wide.for_days(date(2024, 6, 10), date(2024, 6, 12))

    assert same.document["products"] == wide.document["products"]


def test_a_side_input_of_stations_is_taken_over_its_own_full_domain(tmp_path: Path):
    raw = yaml.safe_load((HERE / "registry.yaml").read_text(encoding="utf-8"))
    ring = [[-180, 50], [-130, 50], [-130, 72], [-180, 72], [-180, 50]]
    raw["datasets"]["gauges"]["grid"] = "none"
    raw["datasets"]["gauges"]["full_domain"] = {
        "crs": "EPSG:4326",
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    registry = load_registry(path)
    data = fetch(
        extent="full_domain",
        products={
            "rain": entry(),
            "other": entry(datasets=["gauges"], stations=[{"agency": "noaa_coops", "id": "1"}]),
            "both": {
                "quantity": "rain",
                "input": "rain",
                "class": "rainfall",
                "timestep": "PT1H",
                "steps": [{"decision": "merge", "option": "pair", "inputs": {"second": "other"}}],
            },
        },
    )

    block, _ = first_part(
        project(tmp_path, data, registry), [listing(), listing("gauges", station="1")], registry=registry
    )

    side = block["entries"]["both"]["inputs"][1]
    assert side["label"] == "other"
    assert side.get("region", block["entries"]["both"]["region"]) == block["entries"]["other"]["region"]


def test_a_step_of_three_months_is_not_read_as_three_minutes(tmp_path: Path):
    try:
        request = resolve(tmp_path, fetch(products={"rain": entry(timestep="P3M")}))
    except ConfigurationError:
        return

    stamps = request.requested_extent("rain", "interval_end")["valid_time"]

    assert stamps == ["2024-06-13T00:00:00Z", "2024-06-13T00:00:00Z"]


@pytest.mark.parametrize("listed", [12, 13, 14])
def test_narrowing_with_listed_days_around_a_consumer_equals_resolving(tmp_path: Path, listed: int):
    data = fetch(
        products={
            "rain": entry(datasets=["gauges"]),
            "later": {
                "quantity": "rain",
                "input": "rain",
                "class": "rainfall",
                "timestep": "PT1H",
                "steps": [step("ahead")],
            },
        },
        lost_days=[{"dataset": "gauges", "day": f"2024-06-{listed}"}],
    )
    gap = listing("gauges", states={date(2024, 6, listed): DayState.not_published})
    wide = resolve(tmp_path, {**data, "time": {"first": "2024-06-09", "last": "2024-06-13"}}, gap)

    for first, last in ((10, 11), (10, 12), (11, 13)):
        stated = {"first": f"2024-06-{first}", "last": f"2024-06-{last}"}
        fresh = resolve(tmp_path, {**data, "time": stated}, gap)
        narrowed = wide.for_days(date(2024, 6, first), date(2024, 6, last))
        assert narrowed.document["products"] == fresh.document["products"], stated


@pytest.mark.parametrize(("timestep", "end"), [("PT0.5H", "00:30:00"), ("P1DT12H", "36"), ("P1W", "week")])
def test_the_first_interval_end_follows_the_time_step(tmp_path: Path, timestep: str, end: str):
    data = fetch(time={"first": "2024-06-01", "last": "2024-06-30"}, products={"rain": entry(timestep=timestep)})

    stamp = resolve(tmp_path, data).requested_extent("rain", "interval_end")["valid_time"][0]

    expected = {"00:30:00": "2024-06-01T00:30:00Z", "36": "2024-06-02T12:00:00Z", "week": "2024-06-08T00:00:00Z"}
    assert stamp == expected[end]
