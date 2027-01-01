"""Sets and deliveries: written into the second part, and checked by entries and by stored records."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import Point

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import Registry
from hydro_fetch.query import command
from hydro_fetch.query.project import load_project
from hydro_fetch.query.request import Request, read_request, resolve_request
from hydro_fetch.query.results import check_sets
from hydro_fetch.query.span import CoverageListing
from tests.query.test_check_stores import write_estate
from tests.query.test_request import listing
from tests.query.test_results import product
from tests.query.test_wanted_results import level, load, rain, registry  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

ENTRIES = {"rain": rain(), "other_rain": rain(), "stage": level("NAVD88")}


def comparison(baseline: Any = "rain", variants: Any = ("other_rain",), **changes: Any) -> dict[str, Any]:
    base = {
        "name": "study",
        "baseline": baseline,
        "variants": list(variants),
        "periods": {"first": "2024-06-10", "last": "2024-06-11"},
        "measures": [{"measure": "difference", "settings": {}}],
        "matching": {"method": "nearest", "reducer": "sum", "smallest_share": 0.5},
    }
    return {**base, **changes}


def data(*sets: Mapping[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "location": {"points": "gages.geojson", "buffer": {"distance": 1, "unit": "km"}},
        "time": {"first": "2024-06-10", "last": "2024-06-12"},
        "products": dict(ENTRIES),
        "comparisons": [dict(item) for item in sets],
        "raw_store": None,
        "retain_raw": False,
        **changes,
    }


def stored(product_name: str) -> dict[str, str]:
    return {"store": "other", "product": product_name}


def request_of(tmp_path: Path, registry: Registry, *sets: Mapping[str, Any]) -> Request:  # noqa: F811
    """A request whose sets name the store `other`, whose root the test gives to `check_sets`."""
    estate = estate_of(tmp_path, *sets)
    loaded = load_project("demo", "demo", estate=estate, machine="desk", registry=registry)
    return resolve_request(loaded, listings(), registry=registry)


def listings() -> list[CoverageListing]:
    return [listing("gauges"), listing("radar"), listing("gauges", station="A")]


def resolve(tmp_path: Path, asked: Mapping[str, Any], registry: Registry) -> Request:  # noqa: F811
    return resolve_request(load(tmp_path, asked, registry), listings(), registry=registry)


def estate_of(tmp_path: Path, *sets: Mapping[str, Any]) -> Path:
    """An estate whose project has a location on the grid of the registry and names the store `other`."""
    location = {"points": "shape.geojson", "buffer": {"distance": 1, "unit": "km"}}
    return write_estate(
        tmp_path / "project",
        data(*sets, stores_file="stores.yaml", location=location),
        {"other": ("derived", tmp_path / "store")},
        geometry=Point(0.5, 0.5),
    )


def put(tmp_path: Path, name: str, kind: str, **changes: Any) -> None:
    folder = tmp_path / "store" / name
    folder.mkdir(parents=True)
    product(folder / "part.nc", kind, **changes)


def test_sets_and_deliveries_stand_in_the_second_part(tmp_path: Path, registry: Registry):  # noqa: F811
    delivery = {"product": "rain", "form": "table", "settings": {"decimals": 2}}
    stated = comparison(yardstick="rain")
    request = resolve(tmp_path, data(stated, deliveries=[delivery]), registry)
    plain = resolve(tmp_path / "plain", data(), registry)

    [record] = request.document["results"]["sets"]
    assert record == {
        "name": "study",
        "baseline": "rain",
        "variants": ["other_rain"],
        "yardstick": "rain",
        "periods": [{"first": "2024-06-10", "last": "2024-06-11"}],
        "measures": [{"decision": "check", "option": "difference", "settings": {}}],
        "method": {"decision": "spatial_method", "option": "nearest", "settings": {}},
        "reducer": {"decision": "temporal_reducer", "option": "sum", "settings": {"missing": 0}},
        "share": 0.5,
    }
    assert request.document["results"]["deliveries"] == [delivery]
    assert request.products_digest == plain.products_digest
    assert request.results_digest != plain.results_digest
    request.save(tmp_path / "request.json")
    assert read_request(tmp_path / "request.json").document == request.document


@pytest.mark.parametrize(
    ("changes", "where", "word"),
    [
        ({"variants": ["stage"]}, "comparisons.0.measures.0", "stage beside rain"),
        ({"yardstick": "stage"}, "comparisons.0.measures.0", "stage beside rain"),
        ({"measures": [{"measure": "wet_days", "settings": {}}]}, "comparisons.0.measures.0", "two roles"),
        ({"measures": [{"measure": "on_grid", "settings": {"threshold": 1}}]}, "comparisons.0.measures.0", "two roles"),
        ({"measures": [{"measure": "nothing", "settings": {}}]}, "comparisons.0.measures.0", "no such option"),
        (
            {"matching": {"method": "nothing", "reducer": "sum", "smallest_share": 0.5}},
            "comparisons.0.matching.method",
            "no such option",
        ),
    ],
)
def test_a_set_that_cannot_fit_is_refused_while_resolving(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
    changes,
    where,
    word,
):
    with pytest.raises(ConfigurationError) as caught:
        resolve(tmp_path, data(comparison(**changes)), registry)

    assert any(item.where == where and word in item.message for item in caught.value.problems), caught.value


def test_a_product_of_another_store_is_checked_by_its_record(tmp_path: Path, registry: Registry):  # noqa: F811
    put(tmp_path, "fits", "amount")
    put(tmp_path, "levels", "level")
    sets = [
        comparison(variants=[stored("fits"), stored("gone")]),
        comparison(baseline=stored("levels"), variants=["rain"], name="other_way"),
    ]
    request = request_of(tmp_path, registry, *sets)
    roots = {"other": tmp_path / "store"}

    with pytest.raises(ConfigurationError) as caught:
        check_sets(request, roots, registry=registry)

    assert {item.where for item in caught.value.problems} == {"comparisons.1.measures.0"}
    assert all("rain beside levels of store other" in item.message for item in caught.value.problems)


def test_an_absent_product_is_named_once_and_refuses_nothing(tmp_path: Path, registry: Registry):  # noqa: F811
    put(tmp_path, "fits", "amount")
    sets = [
        comparison(variants=[stored("fits"), stored("gone")]),
        comparison(baseline=stored("gone"), name="no_baseline"),
    ]
    request = request_of(tmp_path, registry, *sets)

    assert check_sets(request, {"other": tmp_path / "store"}, registry=registry) == (("other", "gone"),)


@pytest.mark.parametrize(("variant", "status"), [("levels", 1), ("gone", 0)])
def test_the_store_check_of_the_command_checks_the_sets(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
    capsys,
    variant,
    status,
):
    put(tmp_path, "levels", "level")
    estate = estate_of(tmp_path, comparison(variants=[stored(variant)]))
    files = []
    for index, found in enumerate(listings()):
        files.append(tmp_path / f"{index}.json")
        files[-1].write_text(found.model_dump_json(), encoding="utf-8")
    argv = ["demo", "demo", "--coverage", *map(str, files), "--output", str(tmp_path / "request.json")]
    argv += ["--estate", str(estate), "--machine", "desk", "--check-stores"]

    assert command.main(argv) == status

    printed = capsys.readouterr()
    if status:
        assert "levels of store other beside rain" in printed.err
    else:
        assert "set product absent: gone of store other" in printed.out
    assert (tmp_path / "request.json").exists()


def test_an_entry_that_starts_from_another_has_its_stations(tmp_path: Path, registry: Registry):  # noqa: F811
    again = {"quantity": "stage", "input": "stage", "class": "time_series", "timestep": "P1D", "steps": []}
    asked = data(comparison(baseline="stage", variants=["again"]), products={**ENTRIES, "again": again})

    [record] = resolve(tmp_path, asked, registry).document["results"]["sets"]

    assert record["variants"] == ["again"]
