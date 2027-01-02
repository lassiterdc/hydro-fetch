"""The resolved request: its bytes, digests, keys, regions, features, saving and narrowing."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import geopandas
import pytest
import yaml
from shapely.geometry import Point, box

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.identity import Identity, MethodStep, Parent, SourceEntry, derive
from hydro_fetch.product.options import Registry, load_registry
from hydro_fetch.query.project import Project, load_project
from hydro_fetch.query.request import Request, first_part, read_request, resolve_request
from hydro_fetch.query.span import CoverageFile, CoverageListing, DayState

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

HERE = Path(__file__).parent
DAY = timedelta(days=1)

_EXTRA = {
    "ahead": {"margins": {"input": {"cells": 2, "days_before": 0, "days_after": 1}}},
    "monthly": {"margins": {"input": {"cells": 0, "whole_period": "P1M"}}},
}


def registry_with(tmp_path: Path, extra: Mapping[str, Any] | None = None) -> Registry:
    """The configuration tests' registry with options that have margins."""
    raw = yaml.safe_load((HERE / "registry.yaml").read_text(encoding="utf-8"))
    base = raw["decisions"]["estimator"]["options"]["ratio"]
    for name, change in {**_EXTRA, **(extra or {})}.items():
        option = {key: value for key, value in base.items() if key not in ("settings", "known_issues")}
        raw["decisions"]["estimator"]["options"][name] = {**option, **change}
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return load_registry(path)


def entry(**changes: Any) -> dict[str, Any]:
    base = {"quantity": "rain", "datasets": ["radar"], "class": "rainfall", "timestep": "PT1H", "steps": []}
    return {**base, **changes}


def step(option: str = "ratio", **changes: Any) -> dict[str, Any]:
    settings = {"upper": 20} if option == "ratio" else {}
    return {"decision": "estimator", "option": option, "settings": settings, **changes}


def fetch(**changes: Any) -> dict[str, Any]:
    base = {
        "location": {"points": "gages.geojson", "buffer": {"distance": 5, "unit": "km"}},
        "time": {"first": "2024-06-10", "last": "2024-06-12"},
        "products": {"rain": entry()},
        "raw_store": None,
        "retain_raw": False,
    }
    merged = {**base, **changes}
    return {key: value for key, value in merged.items() if value is not None or key == "raw_store"}


def project(
    folder: Path,
    data: Mapping[str, Any],
    registry: Registry,
    *,
    points: tuple[tuple[float, float], ...] = ((-90.0, 35.0),),
    files: Mapping[str, geopandas.GeoDataFrame] | None = None,
) -> Project:
    estate = folder / "estate"
    project_folder = estate / "demo" / "demo"
    project_folder.mkdir(parents=True, exist_ok=True)
    (project_folder / "fetch.yaml").write_text(yaml.safe_dump(dict(data), sort_keys=False), encoding="utf-8")
    geopandas.GeoDataFrame(geometry=[Point(*point) for point in points], crs="EPSG:4326").to_file(
        project_folder / "gages.geojson", driver="GeoJSON"
    )
    for name, frame in (files or {}).items():
        frame.to_file(project_folder / name, driver="GeoJSON")
    machines = estate / "machines"
    machines.mkdir(exist_ok=True)
    (machines / "desk.yaml").write_text(
        f"stores: {{}}\ndescription: m {folder.name}\noutputs_root: /out\n", encoding="utf-8"
    )
    return load_project("demo", "demo", estate=estate, machine="desk", registry=registry)


def listing(
    dataset: str = "radar",
    *,
    first: date = date(2024, 1, 1),
    last: date = date(2024, 12, 31),
    published_to: date = date(2024, 12, 31),
    states: Mapping[date, DayState] | None = None,
    mark: str = "v1",
    station: str | None = None,
) -> CoverageListing:
    days = {}
    day = first
    while day <= last:
        days[day] = DayState.published if day <= published_to else DayState.not_published
        day += DAY
    days.update(states or {})
    return CoverageListing(
        dataset=dataset,
        station=station,
        first=first,
        last=last,
        looked_up_at=datetime(2025, 1, 1, tzinfo=UTC),
        days=days,
        files=[CoverageFile(name="a.nc", days=[first], area="all", mark=mark)],
    )


def resolve(tmp_path: Path, data: Mapping[str, Any], *listings: CoverageListing, **kwargs: Any) -> Request:
    registry = registry_with(tmp_path)
    return resolve_request(project(tmp_path, data, registry, **kwargs), listings or [listing()], registry=registry)


def products(request: Request, label: str = "rain") -> Mapping[str, Any]:
    return request.document["products"]["entries"][label]


# ---------------------------------------------------------------- bytes, digests and saving


def test_two_folders_and_machine_files_give_equal_bytes_and_no_path(tmp_path: Path):
    requests = [resolve(tmp_path / name, fetch()) for name in ("one", "second")]

    assert requests[0].to_bytes() == requests[1].to_bytes()
    assert str(tmp_path).encode() not in requests[0].to_bytes()
    assert b"gages.geojson" not in requests[0].to_bytes()


def test_a_saved_request_reads_back_equal_and_a_changed_content_is_refused(tmp_path: Path):
    request = resolve(tmp_path, fetch())
    path = tmp_path / "request.json"
    request.save(path)

    assert read_request(path) == request
    assert read_request(path).to_bytes() == request.to_bytes()
    assert not list(tmp_path.glob("*.tmp"))

    path.write_bytes(request.to_bytes().replace(b'"v1"', b'"v2"'))
    with pytest.raises(ConfigurationError, match="does not match"):
        read_request(path)


def test_the_digest_follows_the_location_file_and_a_file_mark(tmp_path: Path):
    base = resolve(tmp_path / "a", fetch())
    moved = resolve(tmp_path / "b", fetch(), points=((-90.0, 35.001),))
    marked = resolve(tmp_path / "c", fetch(), listing(mark="v2"))

    assert len({base.products_digest, moved.products_digest, marked.products_digest}) == 3
    assert base.results_digest == moved.results_digest == marked.results_digest


def test_a_limit_changes_the_second_part_and_not_the_first(tmp_path: Path):
    def group(limit: int) -> dict[str, Any]:
        return {
            "products": {"input": "rain"},
            "periods": "whole_span",
            "smallest_share": 0.5,
            "options": [{"option": "check", "limits": {"upper": limit}}],
        }

    one, two = (resolve(tmp_path / str(limit), fetch(wanted_results=[group(limit)])) for limit in (1, 2))

    assert one.products_digest == two.products_digest
    assert one.results_digest != two.results_digest


def test_a_listing_is_needed_for_every_look_up(tmp_path: Path):
    registry = registry_with(tmp_path)
    loaded = project(tmp_path, fetch(), registry)
    with pytest.raises(ConfigurationError, match="no listing is given for radar"):
        resolve_request(loaded, [listing("gauges")], registry=registry)


def test_a_step_with_another_time_step_than_its_entry_is_refused_before_retrieval(tmp_path: Path):
    setting = {"text": "Time step of the result.", "type": "str", "contested": {"values": ["PT1H", "P1D"]}}
    stepped = {"settings": {"timestep": setting}}
    registry = registry_with(tmp_path, {"stepped": stepped})

    def loaded(folder: str, *timesteps: str) -> Project:
        steps = [step("stepped", settings={"timestep": value}) for value in timesteps]
        return project(tmp_path / folder, fetch(products={"rain": entry(timestep="PT1H", steps=steps)}), registry)

    with pytest.raises(ConfigurationError, match="the steps give the time step P1D"):
        first_part(loaded("last", "PT1H", "P1D"), [listing()], registry=registry)
    first_part(loaded("agrees", "P1D", "PT1H"), [listing()], registry=registry)


# ---------------------------------------------------------------- keys, grids, margins and regions


def test_the_keys_are_those_the_product_classes_give(tmp_path: Path):
    data = fetch(
        products={
            "rain": entry(steps=[step()]),
            "later": {
                "quantity": "rain",
                "input": "rain",
                "class": "rainfall",
                "timestep": "PT1H",
                "steps": [{"decision": "merge", "option": "pair", "inputs": {"second": "rain"}}],
            },
        }
    )
    request = resolve(tmp_path, data)

    source = SourceEntry("radar", "1", "observed")
    first = MethodStep("estimator", "ratio", {"upper": 20.0, "count": 1}, produces=("x",))
    one = derive([Parent(Identity.from_source(source, ("x",)), {}, "source")], [first], variables=("x",))
    pair = MethodStep("merge", "pair", produces=("y",))
    parents = [Parent(one, {}, "input"), Parent(one, {}, "second")]
    two = derive(parents, [pair], variables=("y",))

    assert [item["key"] for item in products(request, "later")["steps"]] == [item.key for item in two.steps]
    assert [item["key"] for item in products(request, "later")["sources"]] == [source.key]
    assert [item.key for item in request.steps("later")] == [two.steps[-1].key]


def test_a_margin_widens_the_region_and_the_days_of_its_input(tmp_path: Path):
    plain = resolve(tmp_path / "plain", fetch(products={"rain": entry(steps=[step()])}))
    wide = resolve(tmp_path / "wide", fetch(products={"rain": entry(steps=[step("ahead")])}))

    assert "region" not in products(plain)["inputs"][0]
    assert products(plain)["inputs"][0]["days"] == ["2024-06-10", "2024-06-12"]
    record = products(wide)["inputs"][0]
    assert record["days"] == ["2024-06-10", "2024-06-13"]
    assert record["read"][-1] == "2024-06-13"

    def bounds(area: Mapping[str, Any]) -> tuple[float, ...]:
        xs, ys = zip(*area["geometry"]["coordinates"][0], strict=True)
        return min(xs), min(ys), max(xs), max(ys)

    inner, outer = bounds(products(wide)["region"]), bounds(record["region"])
    assert outer[0] == pytest.approx(inner[0] - 0.02) and outer[3] == pytest.approx(inner[3] + 0.02)


def test_the_grid_follows_from_the_options_and_without_one_an_extent_is_needed(tmp_path: Path):
    written = {"crs": "EPSG:4326", "x": [-130, -60], "y": [20, 55], "nx": 70, "ny": 35}
    extra = {"coarse": {"result_grid": {"grid": written}}, "blind": {"result_grid": "unknown"}}
    registry = registry_with(tmp_path, extra)
    coarse = project(tmp_path / "coarse", fetch(products={"rain": entry(steps=[step("coarse")])}), registry)
    block, _ = first_part(coarse, [listing()], registry=registry)
    assert block["entries"]["rain"]["grid"]["nx"] == 70

    blind = project(tmp_path / "blind", fetch(products={"rain": entry(steps=[step("blind")])}), registry)
    with pytest.raises(ConfigurationError, match="the extent must be stated"):
        first_part(blind, [listing()], registry=registry)

    stated = project(
        tmp_path / "stated", fetch(extent="rectangle", products={"rain": entry(steps=[step("blind")])}), registry
    )
    block, _ = first_part(stated, [listing()], registry=registry)
    assert block["entries"]["rain"]["grid"] is None
    assert block["entries"]["rain"]["region"]["crs"] == "EPSG:4326"


def test_the_full_domain_is_not_widened(tmp_path: Path):
    request = resolve(tmp_path, fetch(extent="full_domain", products={"rain": entry(steps=[step("ahead")])}))

    assert "region" not in products(request)["inputs"][0]
    assert products(request)["extent"] == "full_domain"


def test_the_writer_facts_are_in_the_extent_of_the_position(tmp_path: Path):
    request = resolve(tmp_path, fetch())

    start = request.requested_extent("rain", "interval_start")
    end = request.requested_extent("rain", "interval_end")
    assert start["valid_time"] == ["2024-06-10T00:00:00Z", "2024-06-12T23:00:00Z"]
    assert end["valid_time"] == ["2024-06-10T01:00:00Z", "2024-06-13T00:00:00Z"]
    assert start["horizontal"] == products(request)["region"]
    assert request.lost_days("rain") == {}
    assert json.loads(request.configuration())["entries"]["rain"]["region_rule"]


# ---------------------------------------------------------------- features


def _features(shift: float) -> geopandas.GeoDataFrame:
    shape = box(-90.02 + shift, 34.98, -89.98 + shift, 35.02)
    return geopandas.GeoDataFrame({"name": ["basin"]}, geometry=[shape], crs="EPSG:4326")


def _featured(class_: str = "area_series") -> dict[str, Any]:
    made = entry(
        **{"class": class_},
        steps=[{"decision": "feature_value", "option": "point", "settings": {}}],
        features={"file": "basins.geojson", "name_column": "name", "named_by": "me"},
    )
    return fetch(products={"rain": made})


def test_a_changed_shape_under_one_name_gives_another_step(tmp_path: Path):
    data = _featured()
    one = resolve(tmp_path / "one", data, files={"basins.geojson": _features(0.0)})
    two = resolve(tmp_path / "two", data, files={"basins.geojson": _features(0.005)})

    digest = products(one)["features"]["digest"]
    assert one.document["contents"][digest][0]["name"] == "basin"
    assert one.steps("rain")[0].settings["digest"] == digest
    assert one.steps("rain")[0].key != two.steps("rain")[0].key
    assert products(one)["grid"] is None


def test_the_saved_features_come_back_as_data(tmp_path: Path):
    request = resolve(tmp_path, _featured(), files={"basins.geojson": _features(0.0)})
    request.save(tmp_path / "request.json")

    found = read_request(tmp_path / "request.json").features("rain")

    assert (found.names, found.named_by, found.crs) == (("basin",), "me", "EPSG:4326")
    assert found.digest == products(request)["features"]["digest"]
    assert found.shapes[0].equals(_features(0.0).geometry[0])
    with pytest.raises(ConfigurationError, match="names no features"):
        resolve(tmp_path / "plain", fetch()).features("rain")


@pytest.mark.parametrize(
    ("class_", "shapes", "message"),
    [
        ("time_series", [box(-90.02, 34.98, -89.98, 35.02)], "need the class area_series"),
        ("area_series", [Point(-90.0, 35.0)], "need the class time_series"),
        ("area_series", [box(-90.02, 34.98, -89.98, 35.02), Point(-90.0, 35.0)], "points and areas"),
    ],
)
def test_a_class_that_does_not_fit_the_shapes_is_refused(tmp_path: Path, class_: str, shapes, message: str):
    names = [f"f{index}" for index in range(len(shapes))]
    frame = geopandas.GeoDataFrame({"name": names}, geometry=shapes, crs="EPSG:4326")
    with pytest.raises(ConfigurationError, match=message):
        resolve(tmp_path, _featured(class_), files={"basins.geojson": frame})


# ---------------------------------------------------------------- narrowing


def test_narrowing_equals_resolving_the_narrower_span(tmp_path: Path):
    data = fetch(products={"rain": entry(steps=[step("ahead")])})
    wide = resolve(tmp_path, {**data, "time": {"first": "2024-06-10", "last": "2024-06-20"}})
    narrow = resolve(tmp_path, {**data, "time": {"first": "2024-06-14", "last": "2024-06-15"}})

    found = wide.for_days(date(2024, 6, 14), date(2024, 6, 15))

    assert found.document["products"] == narrow.document["products"]
    assert found.document["contents"] == wide.document["contents"]
    with pytest.raises(ConfigurationError, match="outside the saved span"):
        wide.for_days(date(2024, 6, 9), date(2024, 6, 11))
