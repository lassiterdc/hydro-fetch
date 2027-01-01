"""Reviewer tests: what ``query`` counts as a needed source file must be what the plan retrieves and keeps."""

from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, date, datetime
from fractions import Fraction
from pathlib import Path

import geopandas
import pytest
from shapely.geometry import box
from zarr.core.buffer import default_buffer_prototype

from hydro_fetch.acquisition.checked_store import UnplannedPart
from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.plan import make_plan
from hydro_fetch.acquisition.records import _entry_to_obj, history
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.acquisition.transfer import LocalSource
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import lookup_areas, resolve_request
from hydro_fetch.query.verdict import judge_raw
from tests.query.test_request import entry, fetch, project

from .test_aorc import AT, PART, source
from .test_checked_store import make

__all__ = ["source"]  # the fixture

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

# The western edge of the column of parts 14, -100.1375 exactly, as the double nearest to it.
EDGE = float(Fraction(-31201, 240) + Fraction(14 * 256, 120))


def held(tmp_path: Path, source: Path, name: str, last: str, location: dict, *, fetch_it: bool):
    """Look up 28 December to ``last``, ask for 28 December, retrieve it if told to and judge the raw store."""
    registry = load_registry()
    data = fetch(
        location=location,
        time={"first": "2024-12-28", "last": "2024-12-28"},
        products={"rain": entry(datasets=["aorc"], quantity="rainfall")},
    )
    folder = tmp_path / f"project-{name}"
    (folder / "estate" / "demo" / "demo").mkdir(parents=True)
    area = geopandas.GeoDataFrame(geometry=[box(EDGE, 35.0, EDGE + 0.05, 35.05)], crs="EPSG:4326")
    asked = project(folder, data, registry, points=(AT,), files={"area.geojson": area})
    root = tmp_path / "raw"
    adapter = adapter_for("aorc", source=LocalSource(source))
    listing, found = look_up(
        adapter,
        date(2024, 12, 28),
        date.fromisoformat(last),
        root=root,
        run=name,
        folder=tmp_path / name,
        now=datetime(2027, 1, 1, tzinfo=UTC),
        rectangle=lookup_areas(asked, registry=registry)["aorc"],
    )
    request = resolve_request(asked, [listing], registry=registry)
    if fetch_it:
        plan = make_plan(request, [found], {"rain": (date(2024, 12, 28),)}, adapter_of=lambda _: adapter)
        with claimed(root, name):
            for unit in plan["units"]:
                retrieve_unit(adapter, unit, root=root, run=name, job="job", keep=True)
    records = [_entry_to_obj(item) for item in history(root, "aorc")]
    return judge_raw(request, "rain", records, True, registry=registry)


def test_a_region_on_the_edge_of_a_part_is_held_after_its_plan_is_retrieved(tmp_path: Path, source: Path):
    parts = source / "2024.zarr"
    for column in (13, 14):
        shutil.copyfile(parts / PART.format(0, 18), parts / PART.format(0, column))

    verdict = held(tmp_path, source, "a", "2024-12-28", {"polygon": "area.geojson"}, fetch_it=True)

    assert verdict.missing == ()


def test_a_retrieved_day_stays_held_for_a_longer_look_up(tmp_path: Path, source: Path):
    points = {"points": "gages.geojson", "buffer": {"distance": 5, "unit": "km"}}
    assert held(tmp_path, source, "a", "2024-12-28", points, fetch_it=True).missing == ()

    assert held(tmp_path, source, "b", "2024-12-30", points, fetch_it=False).missing == ()


def test_a_batch_read_refuses_a_part_that_was_not_planned(tmp_path: Path):
    store = make(tmp_path, planned=("a/0",), held=("a/0",))

    async def read() -> list:
        # The wrapper of every zarr release would hand this to the local store, which takes no account of the plan.
        return [item async for item in store._get_many([("a/1", default_buffer_prototype(), None)])]

    with pytest.raises(UnplannedPart, match="a/1"):
        asyncio.run(read())
