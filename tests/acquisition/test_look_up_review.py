"""Review tests of ``Request.reads``: the region through a chain of entries and a closing day accepted as lost."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from shapely.geometry import shape

from hydro_fetch.query.span import DayState
from tests.query.test_request import entry, fetch, registry_with, step
from tests.query.test_verdict import data, files_listing, resolved

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def test_the_region_read_through_a_chain_holds_the_margins_of_both_entries(tmp_path: Path):
    registry = registry_with(tmp_path / "registry")
    chain = {
        "rain": entry(steps=[step("ahead")]),
        "later": {
            "quantity": "rain",
            "input": "rain",
            "class": "rainfall",
            "timestep": "PT1H",
            "steps": [step("ahead")],
        },
    }
    request = resolved(tmp_path / "p", registry, fetch(products=chain), files_listing())
    day = [date(2024, 6, 10)]

    one = shape(request.reads("rain", day)["radar", None].region["geometry"]).bounds
    two = shape(request.reads("later", day)["radar", None].region["geometry"]).bounds

    # `later` reads `rain` two cells beyond its region, and `rain` reads the source two cells beyond that.
    assert two[0] == pytest.approx(one[0] - 0.02) and two[3] == pytest.approx(one[3] + 0.02)


def test_a_lost_closing_day_that_is_not_published_is_not_read(tmp_path: Path):
    registry = registry_with(tmp_path / "registry")
    files = files_listing("gauges", states={date(2024, 6, 15): DayState.not_published})
    request = resolved(tmp_path / "p", registry, data(dataset="gauges", lost=("2024-06-15",)), files)

    reads = request.reads("rain", [date(2024, 6, 14)])["gauges", None]

    # The rule of `input_days`: the file of a listed closing day is read only if it is published.
    assert reads.days == (date(2024, 6, 14),)


def test_a_finer_result_grid_does_not_shrink_what_the_reader_adds(tmp_path: Path):
    fine = {"crs": "EPSG:4326", "x": [-130, -60], "y": [20, 55], "nx": 70000, "ny": 35000}
    registry = registry_with(tmp_path / "registry", {"fine": {"result_grid": {"grid": fine}}})
    chain = {
        # Two source cells of 0.01 degrees, then a grid of 0.001 degrees.
        "rain": entry(steps=[step("ahead"), step("fine")]),
        # Two cells of that finer grid beyond the region of `rain`.
        "later": {
            "quantity": "rain",
            "input": "rain",
            "class": "rainfall",
            "timestep": "PT1H",
            "steps": [step("ahead")],
        },
    }
    request = resolved(tmp_path / "p", registry, fetch(products=chain), files_listing())
    day = [date(2024, 6, 10)]

    one = shape(request.reads("rain", day)["radar", None].region["geometry"]).bounds
    two = shape(request.reads("later", day)["radar", None].region["geometry"]).bounds

    # `rain` is made 0.002 degrees further out, and still needs its two source cells beyond that.
    assert two[0] <= one[0] - 0.002 + 1e-6 and two[3] >= one[3] + 0.002 - 1e-6
