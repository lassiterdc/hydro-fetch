"""Wanted results: checked while the project file is read, and written into the second part of the request."""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import geopandas
import pytest
import yaml
from shapely.geometry import box

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product import options
from hydro_fetch.product.options import Registry, load_registry
from hydro_fetch.query.request import Request, read_request, resolve_request
from hydro_fetch.query.results import Alignment, check_result, facts_of_files
from tests.query.test_request import listing
from tests.query.test_request import project as write_project
from tests.query.test_results import product

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

HERE = Path(__file__).parent


def _registry_data() -> dict[str, Any]:
    """The registry of the rules for results, with a second dataset and the options the cases need."""
    raw = yaml.safe_load((HERE / "results_registry.yaml").read_text(encoding="utf-8"))
    others = yaml.safe_load((HERE / "registry.yaml").read_text(encoding="utf-8"))
    raw["decisions"]["feature_value"] = others["decisions"]["feature_value"]
    raw["decisions"]["feature_value"]["options"]["point"]["kinds"] = [
        {"accepts": {"input": {"kind": "amount", "time": "period"}}, "gives": {"kind": "amount", "time": "period"}}
    ]
    methods = raw["decisions"]["spatial_method"]["options"]
    methods["bilinear"] = copy.deepcopy(methods["nearest"])
    reducers = raw["decisions"]["temporal_reducer"]["options"]
    level_row = [
        {"accepts": {"input": {"kind": "level", "time": "instant"}}, "gives": {"kind": "level", "time": "period"}}
    ]
    reducers["residual"] = {**copy.deepcopy(reducers["mean"]), "datum_from": "none", "kinds": level_row}
    reducers["sum"]["settings"] = {
        "missing": {"text": "an entry of a test", "type": "int", "default": 0, "ground": "nothing may be missing"}
    }
    gauges = raw["datasets"]["gauges"]
    raw["datasets"]["radar"] = {
        **gauges,
        "quantities": {"rain": {"kind": "rate", "time": "period", "closing_file": "same_day"}},
    }
    return raw


@pytest.fixture
def registry(tmp_path: Path, monkeypatch) -> Registry:
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(_registry_data()), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return load_registry(path)


def rain(dataset: str = "gauges", step: str = "P1D", **changes: Any) -> dict[str, Any]:
    return {"quantity": "rain", "datasets": [dataset], "class": "grid", "timestep": step, "steps": [], **changes}


def level(datum: str, reducer: str = "mean") -> dict[str, Any]:
    return {
        "quantity": "stage",
        "datasets": ["gauges"],
        "class": "time_series",
        "timestep": "P1D",
        "datum": datum,
        "stations": [{"agency": "noaa_coops", "id": "A"}],
        "steps": [{"decision": "temporal_reducer", "option": reducer}],
    }


ENTRIES = {
    "rain": rain(),
    "other_rain": rain(),
    "hourly_rate": rain("radar", "PT1H"),
    "navd": level("NAVD88"),
    "navd_too": level("NAVD88"),
    "mllw": level("MLLW"),
    "residual": level("NAVD88", "residual"),
    "residual_too": level("NAVD88", "residual"),
}


def aligned(to: str, reducer: str = "sum", method: str = "nearest") -> dict[str, Any]:
    return {"to": to, "method": {"name": method}, "reducer": {"name": reducer}}


def group(products: Mapping[str, Any], option: str = "difference", **changes: Any) -> dict[str, Any]:
    base = {
        "products": dict(products),
        "periods": "whole_span",
        "smallest_share": 0.5,
        "options": [{"option": option}],
    }
    return {**base, **changes}


def pair(first: str, second: str, reducer: str = "sum", **changes: Any) -> dict[str, Any]:
    return group({"first": first, "second": second}, alignment=aligned(second, reducer), **changes)


def fetch(*groups: Mapping[str, Any], entries: Mapping[str, Any] | None = None, **changes: Any) -> dict[str, Any]:
    used = entries if entries is not None else {"rain": rain()}
    return {
        "location": {"points": "gages.geojson", "buffer": {"distance": 1, "unit": "km"}},
        "time": {"first": "2024-06-10", "last": "2024-06-12"},
        "products": dict(used),
        "wanted_results": [dict(item) for item in groups],
        "raw_store": None,
        "retain_raw": False,
        **changes,
    }


def load(folder: Path, data: Mapping[str, Any], registry: Registry, **kwargs: Any):
    return write_project(folder, data, registry, points=((0.5, 0.5),), **kwargs)


def resolve(folder: Path, data: Mapping[str, Any], registry: Registry, **kwargs: Any) -> Request:
    listings = [listing("gauges"), listing("radar")]
    return resolve_request(load(folder, data, registry, **kwargs), listings, registry=registry)


def refusals(folder: Path, data: Mapping[str, Any], registry: Registry) -> str:
    with pytest.raises(ConfigurationError) as caught:
        load(folder, data, registry)
    return "\n".join(f"{item.where}: {item.message}" for item in caught.value.problems)


def wanted(request: Request) -> list[dict[str, Any]]:
    return request.document["results"]["wanted"]


# ---------------------------------------------------------------- one table of cases, both sources

_RAIN = {"kind": "amount"}
_RATE = {"kind": "rate", "step": "PT1H", "span": ("2026-01-01T00:00Z", "2026-01-31T23:00Z")}
_NAVD = {"kind": "level", "datum": "NAVD88", "features": ["A"]}
_FINISHED = {
    "rain": _RAIN,
    "other_rain": _RAIN,
    "hourly_rate": _RATE,
    "navd": _NAVD,
    "navd_too": _NAVD,
    "mllw": {"kind": "level", "datum": "MLLW", "features": ["A"]},
    "residual": {"kind": "level", "features": ["A"]},
    "residual_too": {"kind": "level", "features": ["A"]},
}

CASES = [
    ({"first": "rain", "second": "other_rain"}, "difference", "sum", None),
    ({"value": "navd"}, "wet_days", None, "datum"),
    ({"value": "rain"}, "wet_days", None, None),
    ({"first": "navd", "second": "navd_too"}, "difference", "mean", None),
    ({"first": "navd", "second": "mllw"}, "difference", "mean", "its datum differs"),
    ({"first": "navd", "second": "residual"}, "difference", "mean", "its datum differs"),
    ({"first": "residual", "second": "residual_too"}, "difference", "mean", None),
    ({"first": "rain", "second": "residual"}, "difference", "mean", "its kind differs"),
    ({"first": "hourly_rate", "second": "rain"}, "difference", "sum", None),
    ({"first": "hourly_rate", "second": "rain"}, "difference", "mean", "its kind differs"),
]


@pytest.mark.parametrize(("products", "option", "reducer", "word"), CASES)
def test_entries_and_finished_products_give_the_same_answer(
    tmp_path: Path, registry: Registry, products, option, reducer, word
):
    second = products.get("second")
    stated = group(products, option, alignment=None if reducer is None else aligned(second, reducer))
    data = fetch(stated, entries={name: ENTRIES[name] for name in products.values()})
    found = {
        name: facts_of_files(name, [product(tmp_path / f"{name}.nc", **_FINISHED[name])]) for name in products.values()
    }
    alignment = None if reducer is None else Alignment(found[second], "nearest", reducer)
    answer = check_result(
        {role: found[name] for role, name in products.items()},
        option,
        {},
        "whole_span",
        0.5,
        alignment=alignment,
        registry=registry,
    )
    finished = "\n".join(f"{item.where}: {item.message}" for item in answer.problems)

    if word is None:
        load(tmp_path, data, registry)
        assert not finished
    else:
        assert word in refusals(tmp_path, data, registry)
        assert word in finished


# ---------------------------------------------------------------- refusals of the project file


def test_every_wrong_result_is_named_with_group_and_option_beside_the_other_problems(
    tmp_path: Path, registry: Registry
):
    data = fetch(
        group({"value": "rain"}, "absent"),
        group({"value": "rain"}, "nearest"),
        group({"value": "rain", "grid": "rain"}, "on_grid"),
        group({"value": "rain"}, options=[{"option": "wet_days", "settings": {"other": 1}}]),
        group({"grid": "rain"}, options=[{"option": "on_grid", "settings": {"threshold": 1}}]),
        group({"value": ["rain", "rain"]}, "wet_days", alignment=aligned("rain")),
        lost_days=[{"dataset": "made_up", "day": "2024-06-01"}],
    )

    found = refusals(tmp_path, data, registry)

    assert "made_up" in found
    for index, words in enumerate(
        [
            ("'absent'", "no such option"),
            ("'nearest'", "no such option"),
            ("'on_grid'", "missing"),
            ("'wet_days'", "unknown setting"),
            ("'on_grid'", "received 0"),
            ("'wet_days'", "takes one"),
        ]
    ):
        line = next(item for item in found.splitlines() if item.startswith(f"wanted_results.{index}.options.0:"))
        assert f"group {index}" in line and all(word in line for word in words), line


@pytest.mark.parametrize("part", ["to", "method", "reducer"])
def test_a_comparison_that_leaves_one_of_three_out_is_refused(tmp_path: Path, registry: Registry, part):
    stated = pair("rain", "other_rain")
    del stated["alignment"][part]

    found = refusals(tmp_path, fetch(stated, entries={"rain": rain(), "other_rain": rain()}), registry)

    assert f"alignment.{part}" in found


def test_a_product_that_only_gives_the_grid_is_not_asked_for_its_kind(tmp_path: Path, registry: Registry):
    stated = pair("rain", "other_rain")
    stated["alignment"] = aligned("navd")
    entries = {"rain": rain(), "other_rain": rain(), "navd": level("NAVD88")}

    load(tmp_path, fetch(stated, entries=entries), registry)


# ---------------------------------------------------------------- the second part


def test_a_result_stands_alone(tmp_path: Path, registry: Registry):
    table = "periods:\n  - {name: storm, start: 2024-06-10, end: 2024-06-11}\n"
    stated = pair(
        "hourly_rate",
        "rain",
        periods=["each_year", {"table": "storms.yaml"}],
        options=[{"option": "difference", "limits": {"upper": 2}}],
    )
    data = fetch(
        stated,
        entries={"rain": rain(), "hourly_rate": rain("radar", "PT1H")},
        quality_flags={"radar": ["verified"], "unused": ["x"]},
    )
    folder = tmp_path / "estate" / "demo" / "demo"
    folder.mkdir(parents=True)
    (folder / "storms.yaml").write_text(table, encoding="utf-8")

    request = resolve(tmp_path, data, registry)

    digest = hashlib.sha256(table.encode()).hexdigest()
    [result] = wanted(request)
    assert result == {
        "products": {"first": "hourly_rate", "second": "rain"},
        "decision": "check",
        "option": "difference",
        "settings": {},
        "periods": [
            "each_year",
            {
                "digest": digest,
                "periods": [{"name": "storm", "start": "2024-06-10T00:00:00Z", "end": "2024-06-11T00:00:00Z"}],
            },
        ],
        "share": 0.5,
        "limits": {"lower": None, "upper": 2.0},
        "left_out": [],
        "flags": {"radar": ["verified"]},
        "alignment": {
            "to": "rain",
            "method": {"decision": "spatial_method", "option": "nearest", "settings": {}},
            "reducer": {"decision": "temporal_reducer", "option": "sum", "settings": {"missing": 0}},
        },
    }
    assert request.document["results"]["files"] == [digest]
    path = tmp_path / "request.json"
    request.save(path)
    assert read_request(path) == request


def test_left_out_periods_apply_by_dataset_through_inputs_and_by_entry_once(tmp_path: Path, registry: Registry):
    june = {"first": "2024-06-01", "last": "2024-06-02"}
    july = {"first": "2024-07-01", "last": "2024-07-02"}
    daily: dict[str, Any] = {"quantity": "rain", "input": "hourly_rate", "class": "grid", "timestep": "P1D"}
    daily["steps"] = [{"decision": "temporal_reducer", "option": "sum"}]
    entries = {
        "hourly_rate": rain("radar", "PT1H"),
        "daily": daily,
        "rain": rain(),
        "other_rain": rain(),
    }
    data = fetch(
        pair("daily", "rain"),
        pair("rain", "other_rain"),
        group({"value": "other_rain"}, "wet_days"),
        entries=entries,
        excluded_periods=[
            {"dataset": "radar", **june},
            {"product": "rain", **july},
            {"dataset": "radar", **june},
            {"product": "hourly_rate", **june},
        ],
    )

    results = wanted(resolve(tmp_path, data, registry))

    assert [item["left_out"] for item in results] == [
        [{"dataset": "radar", **june}, {"product": "rain", **july}],
        [{"product": "rain", **july}],
        [],
    ]


def test_a_changed_limit_method_reducer_or_setting_changes_the_second_digest_only(tmp_path: Path, registry: Registry):
    def stated(limit: int = 1, method: str = "nearest", reducer: str = "sum", missing: int = 0) -> dict[str, Any]:
        alignment = aligned("rain", reducer, method)
        if reducer == "sum":
            alignment["reducer"]["settings"] = {"missing": missing}
        return group(
            {"first": "hourly_rate", "second": "rain"},
            alignment=alignment,
            options=[{"option": "difference", "limits": {"upper": limit}}],
        )

    entries = {"rain": rain(), "hourly_rate": rain("radar", "PT1H", **{"class": "grid"})}
    variants = {
        "base": stated(),
        "limit": stated(limit=2),
        "method": stated(method="bilinear"),
        "setting": stated(missing=1),
    }
    made = {name: resolve(tmp_path / name, fetch(item, entries=entries), registry) for name, item in variants.items()}
    rate_entries = {"rain": rain("radar", "P1D"), "hourly_rate": rain("radar", "PT1H")}
    mean = group({"first": "hourly_rate", "second": "rain"}, alignment=aligned("rain", "mean"))
    mean["options"] = variants["base"]["options"]
    by_mean = resolve(tmp_path / "mean", fetch(mean, entries=rate_entries), registry)

    assert len({item.results_digest for item in (*made.values(), by_mean)}) == 5
    assert len({item.products_digest for item in made.values()}) == 1
    assert resolve(tmp_path / "again", fetch(stated(), entries=entries), registry).to_bytes() == made["base"].to_bytes()
    assert wanted(by_mean)[0]["alignment"]["reducer"]["option"] == "mean"
    assert wanted(made["method"])[0]["alignment"]["method"]["option"] == "bilinear"


def test_a_project_without_wanted_results_has_an_empty_second_part(tmp_path: Path, registry: Registry):
    request = resolve(tmp_path, fetch(), registry)

    results = {key: value for key, value in request.document["results"].items() if key != "digest"}
    assert results == {"wanted": [], "sets": [], "deliveries": [], "files": []}


def _features(*names: str) -> geopandas.GeoDataFrame:
    shapes = [box(0.4, 0.4, 0.6, 0.6)] * len(names)
    return geopandas.GeoDataFrame({"name": list(names)}, geometry=shapes, crs="EPSG:4326")


@pytest.mark.parametrize(("other", "refused"), [("basin", False), ("elsewhere", True)])
def test_features_are_compared_by_their_names_once_they_are_read(
    tmp_path: Path, registry: Registry, other: str, refused: bool
):
    def entry(file: str) -> dict[str, Any]:
        return rain(
            steps=[{"decision": "feature_value", "option": "point"}],
            features={"file": file, "name_column": "name", "named_by": "me"},
            **{"class": "area_series"},
        )

    data = fetch(pair("one", "two"), entries={"one": entry("one.geojson"), "two": entry("two.geojson")})
    files = {"one.geojson": _features("basin"), "two.geojson": _features(other)}

    if refused:
        with pytest.raises(ConfigurationError, match="none of the stations or features"):
            resolve(tmp_path, data, registry, files=files)
    else:
        assert wanted(resolve(tmp_path, data, registry, files=files))[0]["products"]["first"] == "one"
