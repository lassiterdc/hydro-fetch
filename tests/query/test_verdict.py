"""The verdict on a store: one row per field, listed days, raw stores and products of other stores."""

from __future__ import annotations

import ast
import json
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy
import pandas
import pytest
import xarray
from shapely.geometry import shape

from hydro_fetch.failures import ConfigurationError, ProcessingError
from hydro_fetch.product import emit as emit_module
from hydro_fetch.product import options
from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.profile import RELATIONS, load_profile
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval
from hydro_fetch.product.relation import SCOPES
from hydro_fetch.query.request import Request
from hydro_fetch.query.span import CoverageFile, CoverageListing, DayState
from hydro_fetch.query.verdict import Row, Verdict, find_product, input_need, judge, judge_raw

from .test_request import entry, fetch, listing, products, project, registry_with, step

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAY = timedelta(days=1)
AREA = "POLYGON ((-92 33, -88 33, -88 37, -92 37, -92 33))"
ELSEWHERE = "POLYGON ((-70 25, -69 25, -69 26, -70 26, -70 25))"
DEPENDENT = {"wholly": {"window_dependence": {"temporal": "dependent", "spatial": "independent"}}}


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """The request tests' registry, also for the writer, with libraries the shared label holds."""
    folder = tmp_path_factory.mktemp("registry")
    loaded = registry_with(folder, DEPENDENT)
    monkeypatch.setattr(options, "REGISTRY_PATH", folder / "registry.yaml")
    monkeypatch.setattr(emit_module, "load_registry", lambda *_: loaded)
    monkeypatch.setattr(options.metadata, "version", lambda _name: "1")
    return loaded


def each_day(first: date, last: date) -> list[date]:
    return [first + DAY * offset for offset in range((last - first).days + 1)]


def files_listing(
    dataset: str = "radar",
    *,
    first: date = date(2024, 5, 1),
    last: date = date(2024, 9, 30),
    marks: Mapping[date, str | None] | None = None,
    states: Mapping[date, DayState] | None = None,
    area: str = AREA,
) -> CoverageListing:
    """A listing with one file for each published day."""
    base = listing(dataset, first=first, last=last, published_to=last, states=states)
    files = [
        CoverageFile(name=f"{day}.nc", days=[day], area=area, mark=(marks or {}).get(day, "v1"))
        for day in each_day(first, last)
        if base.days[day] is DayState.published
    ]
    return base.model_copy(update={"files": files})


def resolved(folder: Path, registry, data: Mapping[str, Any], *listings: CoverageListing, **kwargs) -> Request:
    from hydro_fetch.query.request import resolve_request

    return resolve_request(project(folder, data, registry, **kwargs), listings or [files_listing()], registry=registry)


def data(
    first: str = "2024-06-10",
    last: str = "2024-06-14",
    *,
    steps: Sequence[Mapping[str, Any]] = (),
    lost: Sequence[str] = (),
    dataset: str = "radar",
    **changes: Any,
) -> dict[str, Any]:
    made = {"class": "grid", "datasets": [dataset], "steps": list(steps), **changes}
    listed = [{"dataset": dataset, "day": day} for day in lost]
    return fetch(
        time={"first": first, "last": last}, products={"rain": entry(**made)}, **({"lost_days": listed} if lost else {})
    )


def store(
    root: Path,
    request: Request,
    files: CoverageListing,
    *,
    label: str = "rain",
    name: str = "made",
    code: str = "code-of-another-release",
) -> Path:
    """Write the product of `label` as a writer of the request would, then spoil its values.

    The values are not a readable file afterwards, so a verdict that opens them fails.
    """
    document = products(request, label)
    position = "interval_end" if document["inputs"][0]["closing_file"] == "next_day" else "interval_start"
    read = {date.fromisoformat(day) for record in document["inputs"] for day in record["read"]}
    retrievals = [
        Retrieval(
            f"https://example.org/{item.name}",
            "2026-02-02T00:00:00Z",
            10,
            "0" * 64,
            files.dataset,
            item.name,
            (str(min(item.days)), str(max(item.days))),
            item.area,
            item.mark,
        )
        for item in files.files
        if read & set(item.days)
    ]
    covered = document["days"]["covered"]
    held = {**document, "days": {**document["days"], "asked": covered}}
    first_part = request.document["products"]
    widened = Request({**request.document, "products": {**first_part, "entries": {label: held}}})
    extent = widened.requested_extent(label, position)
    start = pandas.Timestamp(extent["valid_time"][0]).tz_localize(None)
    values = xarray.Dataset(
        {"rain": (("time", "y", "x"), numpy.ones((1, 2, 2), dtype="float32"))},
        coords={"time": [start], "y": [0.0, 1.0], "x": [0.0, 1.0]},
    )
    path = root / f"{name}.nc"
    root.mkdir(parents=True, exist_ok=True)
    emit(
        Artifact(
            data=values,
            path=path,
            product_class=document["class"],
            format="netcdf",
            extent=extent,
            requested_extent=request.requested_extent(label, position),
            variables=("rain",),
            physical={
                "units": document["unit"],
                "quantity_kind": document["kind"]["kind"],
                "timestep": document["timestep"],
                "timezone": "UTC",
                "crs": document["grid"]["crs"],
                "time_stamp_position": position,
            },
        ),
        origin=FromRequest(
            SourceEntry(files.dataset, "1", "observed"),
            retrievals,
            [dataclass_step(item) for item in request.steps(label)],
            request.lost_days(label),
        ),
        run_context=RunContext(code, "configuration of another project"),
    )
    path.write_bytes(b"not values")
    return path


def dataclass_step(item):
    from dataclasses import replace

    return replace(item, produces=("rain",))


def fields(path: Path) -> dict[str, Any]:
    document = json.loads(Path(f"{path}{SIDECAR_SUFFIX}").read_text(encoding="utf-8"))
    return next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)


def state(path: Path, name: str, value: Any) -> None:
    """Change one field of the record beside `path`."""
    sidecar = Path(f"{path}{SIDECAR_SUFFIX}")
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)[name] = canonical_json(value)
    sidecar.write_text(canonical_json(document), encoding="utf-8")


def rows(verdict: Verdict) -> dict[str, Row]:
    return {row.field: row for row in verdict.table}


def failing(verdict: Verdict) -> set[str]:
    return {row.field for row in verdict.table if row.matches is False}


@pytest.fixture
def made(tmp_path: Path, registry):
    """A request for five days of one radar and a store that holds its product."""
    files = files_listing()
    request = resolved(tmp_path / "p", registry, data(steps=[step()]), files)
    path = store(tmp_path / "store", request, files)
    return request, tmp_path / "store", path


# ---------------------------------------------------------------- the table


def test_a_used_store_has_one_row_for_each_field_and_all_match(made, registry):
    request, root, path = made
    verdict = judge(request, "rain", root, registry=registry)

    assert [row.field for row in verdict.table] == list(load_profile().fields)
    assert failing(verdict) == set()
    assert len(verdict.held) == 5 and verdict.held["2024-06-10"] == (str(path),)
    assert verdict.missing == () and verdict.pieces == ()
    shown = rows(verdict)
    assert shown["code_identity"].matches is None and shown["code_identity"].stored == "code-of-another-release"
    assert shown["code_identity"].requested != shown["code_identity"].stored
    assert shown["config_identity"].requested == request.products_digest != shown["config_identity"].stored
    assert shown["run_id"].matches is None and shown["feature_id"].matches is None


PERTURBED = {
    "conforms_to": "https://example.org/profile/1.0",
    "source_list": [],
    "step_list": [],
    "requested_span": {"valid_time": ["2024-06-11T00:00:00Z", "2024-06-11T00:00:00Z"]},
    "retrieved_span": {"valid_time": ["2024-06-11T00:00:00Z", "2024-06-11T23:00:00Z"]},
    "chain_complete": False,
    "value_versions": {"options": [], "shared": {"labels": ["0"]}},
    "source_files": [],
    "lost_days": [{"dataset": "radar", "day": f"2024-06-{day}"} for day in range(10, 15)],
    "product_class": "time_series",
    "units": "ft",
    "quantity_kind": "amount",
    "timestep": "PT2H",
    "timezone": "EST",
    "crs": "EPSG:3857",
    "datum": "NAVD88",
    "time_stamp_position": "instantaneous",
}


@pytest.mark.parametrize("field", PERTURBED)
def test_each_compared_field_rules_the_store_out_through_its_own_row(made, registry, field):
    request, root, path = made
    state(path, field, PERTURBED[field])
    verdict = judge(request, "rain", root, registry=registry)

    row = rows(verdict)[field]
    assert row.matches is False and row.advice
    assert verdict.held == {} and len(verdict.missing) == 5
    assert field in verdict.reasons["2024-06-10"]


def test_features_are_compared_by_name_and_author(made, registry):
    request, root, path = made
    state(path, "feature_id", ["a"])
    state(path, "feature_authority", "me")
    verdict = judge(request, "rain", root, registry=registry)
    assert rows(verdict)["feature_id"].matches is None and verdict.held


def test_value_versions_of_an_unused_option_make_no_difference(made, registry):
    request, root, path = made
    stored = json.loads(fields(path)["value_versions"])
    stored["options"].append({"decision": "fill", "option": "missing", "labels": ["old"]})
    state(path, "value_versions", stored)
    assert judge(request, "rain", root, registry=registry).held

    stored["options"] = [{"decision": "estimator", "option": "ratio", "labels": [None]}]
    state(path, "value_versions", stored)
    assert failing(judge(request, "rain", root, registry=registry)) == {"value_versions"}


def test_a_buffered_domain_is_served_from_a_larger_store(tmp_path: Path, registry):
    files = files_listing()
    wide = data(steps=[step()])
    wide["location"]["buffer"]["distance"] = 20
    large = resolved(tmp_path / "large", registry, wide, files)
    store(tmp_path / "store", large, files)

    small = resolved(tmp_path / "small", registry, data(steps=[step()]), files)
    verdict = judge(small, "rain", tmp_path / "store", registry=registry)

    assert failing(verdict) == set() and len(verdict.held) == 5
    shown = rows(verdict)
    assert shown["requested_span"].requested["horizontal"] != shown["requested_span"].stored["horizontal"]
    assert shown["code_identity"].stored != shown["code_identity"].requested


def test_the_corner_of_a_clipped_store_is_refused(made, registry):
    request, root, path = made
    held = json.loads(fields(path)["retrieved_span"])
    corners = held["horizontal"]["geometry"]["coordinates"][0]
    clipped = {"type": "Polygon", "coordinates": [[corners[0], corners[1], corners[2], corners[0]]]}
    held["horizontal"] = {"crs": held["horizontal"]["crs"], "geometry": clipped}
    state(path, "retrieved_span", held)
    assert failing(judge(request, "rain", root, registry=registry)) == {"retrieved_span"}


def test_an_input_needs_room_for_the_margin_of_its_reader(tmp_path: Path, registry):
    files = files_listing()
    base = data()
    base["products"]["later"] = {
        "quantity": "rain",
        "input": "rain",
        "class": "grid",
        "timestep": "PT1H",
        "steps": [step("ahead")],
    }
    request = resolved(tmp_path / "p", registry, base, files)
    store(tmp_path / "store", request, files)
    need = input_need(request, "rain")
    assert need is not None

    assert judge(request, "rain", tmp_path / "store", registry=registry).held
    assert input_need(request, "later") is None
    assert need["days"] == ["2024-06-10", "2024-06-15"]
    verdict = judge(request, "rain", tmp_path / "store", need=need, registry=registry)
    assert verdict.held == {} and {"requested_span", "retrieved_span"} <= failing(verdict)


def test_the_region_of_an_input_follows_the_readers_of_its_reader(tmp_path: Path, registry):
    needs = []
    for name, chain in (("one", ("mid",)), ("two", ("mid", "top"))):
        asked = data()
        for label, source in zip(chain, ("rain", "mid"), strict=False):
            asked["products"][label] = {
                "quantity": "rain",
                "input": source,
                "class": "grid",
                "timestep": "PT1H",
                "steps": [step("ahead")],
            }
        request = resolved(tmp_path / name, registry, asked, files_listing())
        need = input_need(request, "rain")
        assert need is not None
        needs.append(shape(need["region"]["geometry"]))

    assert needs[1].contains(needs[0]) and needs[1].area > needs[0].area


def test_a_record_without_its_product_and_a_hidden_folder_are_not_counted(made, registry):
    request, root, path = made
    path.rename(root / ".aside.nc")
    assert (
        judge(request, "rain", root, registry=registry).reasons["2024-06-10"] == "the store holds no finished product"
    )


def test_the_nearest_candidate_is_shown_and_the_others_kept(made, registry):
    request, root, _ = made
    other = store(root / "older", request, files_listing(), name="other")
    state(other, "units", "ft")
    state(other, "timezone", "EST")

    verdict = judge(request, "rain", root, registry=registry)
    assert failing(verdict) == set() and len(verdict.others) == 1
    assert {row.field for row in verdict.others[0].table if row.matches is False} == {"units", "timezone"}
    assert verdict.others[0].held == {}


def test_an_unreadable_record_is_named(made, registry):
    request, root, path = made
    Path(f"{path}{SIDECAR_SUFFIX}").write_text("{", encoding="utf-8")
    with pytest.raises(ProcessingError, match="made.nc"):
        judge(request, "rain", root, registry=registry)


# ---------------------------------------------------------------- listed days


def next_day(first: str, last: str, *, lost: Sequence[str] = ()) -> dict[str, Any]:
    return data(first, last, lost=lost, dataset="gauges")


@pytest.mark.parametrize(("request_lists", "stored_last"), [(True, "2024-07-31"), (False, "2024-08-31")])
def test_a_listed_first_of_august_on_one_side_only(tmp_path: Path, registry, request_lists, stored_last):
    """A July store against a request that lists 1 August, and the reverse with two months."""
    files = files_listing("gauges")
    stored_lost = [] if request_lists else ["2024-08-01"]
    asked_lost = ["2024-08-01"] if request_lists else []
    written = resolved(tmp_path / "w", registry, next_day("2024-07-01", stored_last, lost=stored_lost), files)
    store(tmp_path / "store", written, files)

    request = resolved(tmp_path / "r", registry, next_day("2024-07-01", "2024-07-31", lost=asked_lost), files)
    verdict = judge(request, "rain", tmp_path / "store", registry=registry)
    assert rows(verdict)["lost_days"].matches is True
    assert failing(verdict) == set() and len(verdict.held) == 31

    renewed = files_listing("gauges", marks={date(2024, 8, 1): "v2"})
    later = resolved(tmp_path / "n", registry, next_day("2024-07-01", "2024-07-31", lost=asked_lost), renewed)
    verdict = judge(later, "rain", tmp_path / "store", registry=registry)
    assert failing(verdict) == {"source_files"}
    assert verdict.missing == ("2024-07-31",)


def month(lost: Sequence[str] = ()) -> dict[str, Any]:
    return data("2024-07-01", "2024-07-31", lost=lost, timestep="P1M", steps=[step("monthly")])


def test_july_with_and_without_a_listed_day_serves_only_its_own_list(tmp_path: Path, registry):
    files = files_listing()
    requests = {}
    for name, lost in (("without", []), ("with", ["2024-07-12"])):
        requests[name] = resolved(tmp_path / name, registry, month(lost), files)
        store(tmp_path / f"store-{name}", requests[name], files)

    for stored in requests:
        for asked, request in requests.items():
            verdict = judge(request, "rain", tmp_path / f"store-{stored}", registry=registry)
            assert bool(verdict.held) == (stored == asked)
            assert ("lost_days" in failing(verdict)) == (stored != asked)

    august = resolved(tmp_path / "aug", registry, month(["2024-08-15"]), files)
    assert len(judge(august, "rain", tmp_path / "store-without", registry=registry).held) == 31


def test_a_listed_day_is_named_apart_and_july_is_one_piece(tmp_path: Path, registry):
    request = resolved(tmp_path / "p", registry, data("2024-07-10", "2024-07-12", lost=["2024-07-11"]))
    verdict = judge(request, "rain", tmp_path / "none", registry=registry)
    assert verdict.accepted_as_lost == ("2024-07-11",)
    assert verdict.pieces == (("2024-07-10",), ("2024-07-12",))
    assert verdict.reasons["2024-07-11"] == "accepted as lost"


@pytest.mark.parametrize("published_at_making", [False, True])
def test_a_july_made_before_and_after_a_listed_day_appeared(tmp_path: Path, registry, published_at_making):
    absent = {date(2024, 8, 1): DayState.not_published}
    at_making = files_listing("gauges", states=None if published_at_making else absent)
    asked = next_day("2024-07-01", "2024-07-31", lost=["2024-08-01"])
    written = resolved(tmp_path / "w", registry, asked, at_making)
    store(tmp_path / "store", written, at_making)

    same = resolved(tmp_path / "s", registry, asked, at_making)
    assert len(judge(same, "rain", tmp_path / "store", registry=registry).held) == 31

    appeared = resolved(tmp_path / "a", registry, asked, files_listing("gauges"))
    verdict = judge(appeared, "rain", tmp_path / "store", registry=registry)
    assert bool(verdict.held.get("2024-07-31")) == published_at_making

    gone = resolved(tmp_path / "g", registry, asked, files_listing("gauges", states=absent))
    verdict = judge(gone, "rain", tmp_path / "store", registry=registry)
    assert bool(verdict.held.get("2024-07-31")) != published_at_making


# ---------------------------------------------------------------- raw stores


def raw_records(files: CoverageListing) -> list[dict[str, Any]]:
    entries = [
        {"name": item.name, "days": [str(day) for day in item.days], "area": item.area, "mark": item.mark}
        for item in files.files
    ]
    return [{"kind": "retrieval", "archive": files.dataset, "kept": True, "files": entries}]


def test_a_raw_store_that_keeps_nothing_holds_nothing(tmp_path: Path, registry):
    files = files_listing()
    request = resolved(tmp_path / "p", registry, data(), files)
    verdict = judge_raw(request, "rain", raw_records(files), False, registry=registry)
    assert verdict.held == {} and len(verdict.missing) == 5
    assert verdict.reasons["2024-06-10"] == "raw files are not kept"
    assert judge_raw(request, "rain", None, False, registry=registry) == verdict
    assert "judge_raw" in judge_raw(request, "rain", None, True, registry=registry).reasons["2024-06-10"]


def test_a_raw_store_holds_the_days_whose_files_have_the_current_mark(tmp_path: Path, registry):
    held = files_listing()
    now = files_listing(marks={date(2024, 6, 12): "v2"})
    request = resolved(tmp_path / "p", registry, data(), now)

    verdict = judge_raw(request, "rain", raw_records(held), True, registry=registry)
    assert verdict.missing == ("2024-06-12",)
    assert verdict.held["2024-06-11"] == ("2024-06-11.nc",)

    newer = [*raw_records(held), *raw_records(now)]
    assert judge_raw(request, "rain", newer, True, registry=registry).missing == ()
    withdrawn = [*newer, {"kind": "withdrawal", "archive": "radar", "name": "2024-06-10.nc"}]
    assert judge_raw(request, "rain", withdrawn, True, registry=registry).missing == ("2024-06-10",)
    with pytest.raises(ProcessingError):
        judge_raw(request, "rain", [{"files": []}], True, registry=registry)


# ---------------------------------------------------------------- products of other stores


def test_a_product_is_found_by_its_folder(made, tmp_path: Path):
    request, root, path = made
    assert find_product(tmp_path, "store") == [path]
    assert find_product(tmp_path, "store/absent") is None
    for refused in (str(root), "../store"):
        with pytest.raises(ConfigurationError):
            find_product(tmp_path, refused)

    second = store(root, request, files_listing(), name="second")
    assert find_product(root, ".") == [path, second]
    state(second, "step_list", [])
    with pytest.raises(ConfigurationError, match="several products"):
        find_product(root, ".")


# ---------------------------------------------------------------- the rules stay in `product`


def test_no_relation_of_product_is_written_outside_it():
    package = Path(options.__file__).parent.parent
    words = set(RELATIONS) | set(SCOPES.values())
    # The ledger check compares the relation of two registry settings and was written before this rule.
    before_the_rule = {package / "equivalence" / "divergence_ledger.py"}
    found = {
        path
        for path in package.rglob("*.py")
        if path.parent != package / "product"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and node.value in words
    }
    assert found == before_the_rule
