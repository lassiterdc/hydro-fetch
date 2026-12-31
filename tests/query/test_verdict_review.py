"""Review cases of the verdict: own stations, needs through a chain of readers and records not kept."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hydro_fetch.query.span import CoverageListing
from hydro_fetch.query.verdict import input_need, judge, judge_raw

from .test_request import entry, fetch, step
from .test_verdict import (
    data,
    files_listing,
    raw_records,
    registry,  # noqa: F401
    resolved,
    rows,
    store,
)

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def of_station(station: str) -> CoverageListing:
    """A listing of one station, with files of its own names."""
    base = files_listing()
    files = [item.model_copy(update={"name": f"{station}-{item.name}"}) for item in base.files]
    return base.model_copy(update={"station": station, "files": files})


def two_stations() -> dict:
    stations = {name: [{"agency": "noaa_coops", "id": name}] for name in ("s1", "s2")}
    return fetch(
        time={"first": "2024-06-10", "last": "2024-06-12"},
        products={
            "rain": entry(**{"class": "grid"}, stations=stations["s1"]),
            "other": entry(**{"class": "grid"}, stations=stations["s2"]),
        },
    )


def test_a_raw_store_needs_no_file_of_another_entrys_station(tmp_path: Path, registry):  # noqa: F811
    own, other = of_station("s1"), of_station("s2")
    request = resolved(tmp_path / "p", registry, two_stations(), own, other)

    raw = judge_raw(request, "rain", raw_records(own), True, registry=registry)
    assert raw.missing == ()
    assert raw.held[date(2024, 6, 10).isoformat()] == ("s1-2024-06-10.nc",)


def test_a_product_needs_no_file_of_another_entrys_station(tmp_path: Path, registry):  # noqa: F811
    own, other = of_station("s1"), of_station("s2")
    request = resolved(tmp_path / "p", registry, two_stations(), own, other)
    store(tmp_path / "store", request, own)

    verdict = judge(request, "rain", tmp_path / "store", registry=registry)
    assert rows(verdict)["source_files"].matches is True


def test_the_need_of_an_input_follows_the_readers_of_its_reader(tmp_path: Path, registry):  # noqa: F811
    asked = data()
    for label, source in (("mid", "rain"), ("top", "mid")):
        asked["products"][label] = {
            "quantity": "rain",
            "input": source,
            "class": "grid",
            "timestep": "PT1H",
            "steps": [step("ahead")],
        }
    request = resolved(tmp_path / "p", registry, asked, files_listing())

    # `top` reads one day past day 14 from `mid`, which reads one day past that from `rain`.
    assert input_need(request, "rain")["days"] == ["2024-06-10", "2024-06-16"]


def test_a_retrieval_that_kept_no_files_holds_no_day(tmp_path: Path, registry):  # noqa: F811
    files = files_listing()
    request = resolved(tmp_path / "p", registry, data(), files)
    records = [{**record, "kept": False} for record in raw_records(files)]

    assert judge_raw(request, "rain", records, True, registry=registry).held == {}
