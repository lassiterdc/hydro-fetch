"""What to read for given days, and the area a project can read before anything is looked up."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from shapely.geometry import shape

from hydro_fetch.query.request import lookup_areas
from hydro_fetch.query.verdict import judge_raw

from .test_request import entry, fetch, project, registry_with, step
from .test_verdict import data, files_listing, raw_records, resolved

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAYS = [date(2024, 6, day) for day in range(10, 15)]


@pytest.mark.parametrize(
    ("dataset", "steps", "lost"),
    [
        ("radar", (), ()),
        ("gauges", (), ()),
        ("gauges", (), ("2024-06-12",)),
        ("gauges", (), ("2024-06-15",)),
        ("radar", (step("ahead"),), ("2024-06-15",)),
    ],
)
def test_reads_names_the_files_a_raw_store_needs(tmp_path: Path, dataset: str, steps, lost):
    registry = registry_with(tmp_path / "registry")
    files = files_listing(dataset)
    request = resolved(tmp_path / "p", registry, data(dataset=dataset, steps=steps, lost=lost), files)

    held = judge_raw(request, "rain", raw_records(files), True, registry=registry).held
    assert held
    for day, names in held.items():
        reads = request.reads("rain", [date.fromisoformat(day)])[dataset, None]
        assert {item.name for item in files.files if set(reads.days) & set(item.days)} == set(names)


def test_lookup_areas_holds_every_region_a_request_reads(tmp_path: Path):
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
    loaded = project(tmp_path / "p", fetch(products=chain), registry)
    request = resolved(tmp_path / "p", registry, fetch(products=chain), files_listing())

    west, south, east, north = lookup_areas(loaded, registry=registry)["radar"]

    for label in chain:
        bounds = shape(request.reads(label, DAYS[:1])["radar", None].region["geometry"]).bounds
        assert west < bounds[0] and south < bounds[1] and east > bounds[2] and north > bounds[3]
    assert east - west < 1


def test_lookup_areas_is_the_whole_domain_for_the_full_domain(tmp_path: Path):
    registry = registry_with(tmp_path / "registry")
    loaded = project(tmp_path / "p", fetch(extent="full_domain"), registry)

    assert lookup_areas(loaded, registry=registry) == {"radar": None}
