"""What a verdict says of a product made from products, which names its source files by day."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

import numpy
import pytest
import xarray

from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, RunContext, emit
from hydro_fetch.query.span import CoverageFile, DayState
from hydro_fetch.query.verdict import judge, judge_raw

from .test_request import entry, fetch, step
from .test_verdict import (
    AREA,
    ELSEWHERE,
    data,
    failing,
    fields,
    files_listing,
    raw_records,
    registry,  # noqa: F401
    resolved,
    rows,
    state,
    store,
)

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

FIVE = tuple(f"2024-06-{day}" for day in range(10, 15))


def june(day: int) -> date:
    return date(2024, 6, day)


def parts(files, extra: Sequence[tuple[int, str]] = ()):
    """The listing with more files on some days, each a day and a suffix."""
    added = [
        CoverageFile(name=f"{june(day)}-{suffix}.nc", days=[june(day)], area=AREA, mark="v1") for day, suffix in extra
    ]
    return files.model_copy(update={"files": [*files.files, *added]})


def derive(tmp_path: Path, registry, asked: dict, files) -> Path:  # noqa: F811
    """Write the retrieved product of the request, and a product made from it into `derived`."""
    request = resolved(tmp_path / "w", registry, asked, files)
    first = store(tmp_path / "retrieved", request, files)
    # `store` spoils the values; a parent has to be a readable file.
    xarray.Dataset().to_netcdf(first)
    held = fields(first)
    import json

    recorded = {
        name: json.loads(held[name])
        for name in (
            "units",
            "quantity_kind",
            "timestep",
            "crs",
            "time_stamp_position",
            "requested_span",
            "retrieved_span",
            "lost_days",
        )
    }
    values = xarray.Dataset({"rain": (("y", "x"), numpy.ones((2, 2), dtype="float32"))})
    lost: dict[str, list[str]] = {}
    for item in recorded["lost_days"]:
        lost.setdefault(item["dataset"], []).append(item["day"])
    emit(
        Artifact(
            data=values,
            path=(tmp_path / "derived" / "made.nc"),
            product_class="grid",
            format="netcdf",
            extent=recorded["retrieved_span"],
            requested_extent=recorded["requested_span"],
            variables=("rain",),
            physical={
                "timezone": "UTC",
                **{
                    name: recorded[name]
                    for name in ("units", "quantity_kind", "timestep", "crs", "time_stamp_position")
                },
            },
        ),
        origin=FromParents([ParentArtifact(first)], lost_days=lost),
        run_context=RunContext("code", "configuration"),
    )
    return tmp_path / "derived"


@pytest.fixture(autouse=True)
def folders(tmp_path: Path):
    (tmp_path / "derived").mkdir()


def verdict_of(tmp_path, registry, root, asked, files):  # noqa: F811
    return judge(resolved(tmp_path / "r", registry, asked, files), "rain", root, registry=registry)


def test_a_derived_product_serves_the_request_while_the_listing_is_unchanged(tmp_path: Path, registry):  # noqa: F811
    root = derive(tmp_path, registry, data(), files_listing())
    verdict = verdict_of(tmp_path, registry, root, data(), files_listing())
    assert set(verdict.held) == set(FIVE) and not failing(verdict)
    stored = rows(verdict)["source_files"]
    assert "checksums" in stored.stored[0]
    assert [(dataset, days, area) for dataset, days, area, _ in stored.requested] == [
        ("radar", (day, day), AREA) for day in FIVE
    ]


def test_one_changed_mark_among_the_files_of_a_day_rules_out_that_day_alone(tmp_path: Path, registry):  # noqa: F811
    files = parts(files_listing(), [(12, "b"), (12, "c")])
    root = derive(tmp_path, registry, data(), files)
    changed = files.model_copy(
        update={
            "files": [
                item.model_copy(update={"mark": "v2"}) if item.name == "2024-06-12-b.nc" else item
                for item in files.files
            ]
        }
    )
    verdict = verdict_of(tmp_path, registry, root, data(), changed)
    assert verdict.missing == ("2024-06-12",)
    assert verdict.reasons["2024-06-12"] == "the stored product differs in source_files"


def test_with_a_step_that_reads_a_day_ahead_a_change_rules_out_two_days(tmp_path: Path, registry):  # noqa: F811
    asked = data(steps=[step("ahead")])
    root = derive(tmp_path, registry, asked, files_listing())
    verdict = verdict_of(tmp_path, registry, root, asked, files_listing(marks={june(12): "v2"}))
    assert verdict.missing == ("2024-06-11", "2024-06-12")


def test_a_file_added_gone_or_unmarked_rules_out_its_day_and_so_does_a_day_gone(tmp_path: Path, registry):  # noqa: F811
    files = parts(files_listing(), [(12, "b")])
    root = derive(tmp_path, registry, data(), files)
    without = files.model_copy(update={"files": [f for f in files.files if f.name != "2024-06-12-b.nc"]})
    emptied = files.model_copy(update={"files": [f for f in files.files if f.days != [june(12)]]})
    unmarked = files.model_copy(
        update={
            "files": [
                item.model_copy(update={"mark": None}) if item.name == "2024-06-12-b.nc" else item
                for item in files.files
            ]
        }
    )
    for number, now in enumerate((parts(files, [(12, "c")]), without, unmarked, emptied)):
        verdict = verdict_of(tmp_path / str(number), registry, root, data(), now)
        assert verdict.missing == ("2024-06-12",), number


def test_a_changed_file_outside_the_days_or_the_area_makes_no_difference(tmp_path: Path, registry):  # noqa: F811
    root = derive(tmp_path, registry, data(), files_listing())
    assert not verdict_of(tmp_path / "a", registry, root, data(), files_listing(marks={june(20): "v2"})).missing

    def with_far_file(mark: str):
        base = files_listing()
        far = CoverageFile(name="far.nc", days=[june(12)], area=ELSEWHERE, mark=mark)
        return base.model_copy(update={"files": [*base.files, far]})

    assert not failing(verdict_of(tmp_path / "b", registry, root, data(), with_far_file("v2")))


def test_a_day_with_two_checksums_is_ruled_out(tmp_path: Path, registry):  # noqa: F811
    import json

    from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

    root = derive(tmp_path, registry, data(), files_listing())
    sidecar = root / f"made.nc{SIDECAR_SUFFIX}"
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    about = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
    groups = json.loads(about["source_files"])
    groups[0]["checksums"].append([["2024-06-12", "2024-06-12"], "0" * 64])
    about["source_files"] = json.dumps(groups)
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    verdict = verdict_of(tmp_path, registry, root, data(), files_listing())
    assert verdict.missing == ("2024-06-12",)


def of_station(station: str, mark: str = "v1"):
    """A listing of one station with files of its own names, under the area of the other."""
    base = files_listing()
    files = [item.model_copy(update={"name": f"{station}-{item.name}", "mark": mark}) for item in base.files]
    return base.model_copy(update={"station": station, "files": files})


def test_a_retrieved_product_of_two_stations_in_one_area_serves_one_of_them(tmp_path: Path, registry):  # noqa: F811
    stations = {name: [{"agency": "noaa_coops", "id": name}] for name in ("s1", "s2")}
    window = {"first": "2024-06-10", "last": "2024-06-14"}
    asked = fetch(
        time=window,
        products={
            "rain": entry(**{"class": "grid"}, stations=stations["s1"]),
            "other": entry(**{"class": "grid"}, stations=stations["s2"]),
        },
    )
    own, other = of_station("s1"), of_station("s2")
    request = resolved(tmp_path / "w", registry, asked, own, other)
    both = own.model_copy(update={"station": None, "files": [*own.files, *other.files]})
    path = store(tmp_path / "store", request, both)
    # The made-up product is a grid; name its station as a series would, so only the files are in question.
    state(path, "feature_id", ["s1"])
    state(path, "feature_authority", "noaa_coops")

    for name, now in (("current", other), ("changed", of_station("s2", "v2"))):
        again = resolved(tmp_path / name, registry, asked, own, now)
        assert not judge(again, "rain", tmp_path / "store", registry=registry).missing, name
    stale = resolved(tmp_path / "stale", registry, asked, of_station("s1", "v2"), other)
    assert judge(stale, "rain", tmp_path / "store", registry=registry).missing


def sparse(mark: str = "v1"):
    """Files from 10 to 12 June, one of them without the 11th."""
    base = files_listing(first=june(10), last=june(12))
    whole = CoverageFile(name="whole.nc", days=[june(10), june(11), june(12)], area=AREA, mark="v1")
    gapped = CoverageFile(name="gapped.nc", days=[june(10), june(12)], area=AREA, mark=mark)
    return base.model_copy(update={"files": [whole, gapped]})


def test_a_file_with_a_day_absent_rules_out_only_the_days_it_holds(tmp_path: Path, registry):  # noqa: F811
    asked = data("2024-06-10", "2024-06-12")
    root = derive(tmp_path, registry, asked, sparse())
    assert len(verdict_of(tmp_path / "a", registry, root, asked, sparse()).held) == 3
    changed = verdict_of(tmp_path / "b", registry, root, asked, sparse("v2"))
    assert changed.missing == ("2024-06-10", "2024-06-12") and set(changed.held) == {"2024-06-11"}


def test_a_raw_store_keeps_the_runs_of_a_file(tmp_path: Path, registry):  # noqa: F811
    request = resolved(tmp_path / "p", registry, data("2024-06-10", "2024-06-12"), sparse())
    verdict = judge_raw(request, "rain", raw_records(sparse()), True, registry=registry)
    assert verdict.missing == ()


def test_a_day_not_published_is_not_asked(tmp_path: Path, registry):  # noqa: F811
    absent = files_listing(states={june(12): DayState.not_published})
    root = derive(tmp_path, registry, data(), absent)
    verdict = verdict_of(tmp_path, registry, root, data(), absent)
    assert verdict.not_published == ("2024-06-12",) and not verdict.missing
