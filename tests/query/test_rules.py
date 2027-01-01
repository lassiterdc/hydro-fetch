"""Each rule over several fields, broken once through the reading that runs it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.orchestration.machine import read_settings
from hydro_fetch.query import rules
from hydro_fetch.query.config import FetchConfig, NamedPeriodTable
from hydro_fetch.query.entries import Preserved
from hydro_fetch.query.project import load_project

from .test_choices import REGISTRY, SUM, _entry, _from, _project, _shared_name_registry, _step
from .test_project import _DEFAULT_FETCH, _DEFAULT_MACHINE, _DEFAULT_STORES, _write_estate
from .test_project import REGISTRY as PLAIN

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

FEATURES = {"file": "f.geojson", "name_column": "name", "named_by": "USGS"}
AREA = _step("feature_value", "area_mean")
DAY = {"first": "2024-06-02", "last": "2024-06-01"}
COMPARISON = {
    "name": "study",
    "baseline": "rain",
    "variants": ["rain"],
    "periods": {"first": "2024-06-01", "last": "2024-06-30"},
    "measures": [{"measure": "difference", "settings": {}}],
    "matching": {"method": "nearest", "reducer": "sum", "smallest_share": 0.5},
}


def _group(**changes: Any) -> dict[str, Any]:
    group = {
        "products": {"input": "rain"},
        "periods": "whole_span",
        "smallest_share": 0.5,
        "options": [{"option": "check"}],
    }
    return {**group, **changes}


def _fetch(products: dict[str, Any] | None = None, registry: Any = REGISTRY, preserved: bool = False, **more: Any):
    data = _project({"rain": _entry()} if products is None else products, **more)
    context = Preserved(None, registry=registry) if preserved else registry
    return lambda tmp_path: FetchConfig.model_validate(data, context=context)


def _limits(**limits: Any):
    return _fetch(wanted_results=[_group(options=[{"option": "check", "limits": limits}])])


def _periods(*periods: tuple[str, str, str]):
    rows = [{"name": name, "start": start, "end": end} for name, start, end in periods]
    return lambda tmp_path: NamedPeriodTable.model_validate({"periods": rows})


def _load(**files: str):
    def read(tmp_path: Path) -> None:
        estate = _write_estate(tmp_path, **files)
        load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=PLAIN)

    return read


def _settings(run: dict[str, Any]):
    def read(tmp_path: Path) -> None:
        path = tmp_path / "machine.yaml"
        path.write_text(yaml.safe_dump({"run": run}), encoding="utf-8")
        read_settings(path, "local", [])

    return read


def _shared(tmp_path: Path) -> None:
    group = _group(products={"of": "rain"}, options=[{"option": "mean"}])
    registry = _shared_name_registry(tmp_path)
    comparison = {**COMPARISON, "matching": {"method": "nearest", "reducer": "mean", "smallest_share": 0.5}}
    _fetch(registry=registry, wanted_results=[group], comparisons=[comparison])(tmp_path)


LOCAL = {"cores": 1, "memory": "1 GB"}

CASES: dict[str, Callable[[Path], Any]] = {
    "one_source_for_an_entry": _fetch({"rain": _entry(input="rain")}),
    "input_entry_states_no_datum": _fetch({"rain": _entry(), "next": {**_from("rain"), "datum": "MLLW"}}),
    "entry_without_stations_needs_a_location": _fetch(extent=None),
    "raw_store_is_stated_for_datasets": lambda tmp_path: FetchConfig.model_validate(
        {"extent": "full_domain", "products": {"rain": _entry()}, "retain_raw": False}, context=REGISTRY
    ),
    "time_in_order": _fetch(time=DAY),
    "excluded_period_in_order": _fetch(excluded_periods=[{"dataset": "radar", **DAY}]),
    "excluded_period_names_one_thing": _fetch(excluded_periods=[{"first": "2024-06-01", "last": "2024-06-02"}]),
    "excluded_period_names_a_product": _fetch(
        excluded_periods=[{"product": "gone", "first": "2024-06-01", "last": "2024-06-02"}]
    ),
    "wanted_result_names_a_product": _fetch(wanted_results=[_group(products={"input": "gone"})]),
    "delivery_names_a_product": _fetch(deliveries=[{"product": "gone", "form": "csv", "settings": {}}]),
    "comparison_names_differ": _fetch(comparisons=[COMPARISON, COMPARISON]),
    "comparison_period_in_order": _fetch(comparisons=[{**COMPARISON, "periods": [DAY]}]),
    "comparison_names_a_product": _fetch(comparisons=[{**COMPARISON, "variants": ["gone"]}]),
    "stores_file_is_stated_for_stores": _fetch(raw_store="mrms_raw"),
    "input_names_an_entry": _fetch({"next": _from("gone")}),
    "inputs_make_no_circle": _fetch({"a": _from("b"), "b": _from("a")}),
    "step_choice_fits_the_registry": _fetch({"rain": _entry("radar", _step("reducer", "no_such"))}),
    "preserved_step_is_accepted": _fetch({"rain": _entry("radar", _step("reducer", "no_such"))}, preserved=True),
    "datasets_supply_the_quantity": _fetch({"rain": _entry("no_such")}),
    "datum_only_for_a_level": _fetch({"rain": _entry(datum="MLLW")}),
    "dataset_without_a_grid_needs_a_station": _fetch({"tide": _entry("tide_gauges", stations=None)}),
    "one_datum_for_a_station": _fetch({"a": _entry("tide_gauges"), "b": _entry("tide_gauges", datum="NAVD88")}),
    "step_gives_a_product": _fetch({"rain": _entry("radar", _step("description", "check"))}, registry=PLAIN),
    "step_has_its_feature_file": _fetch({"basins": _entry("totals", AREA)}),
    "feature_file_is_used": _fetch({"basins": _entry("totals", SUM, features=FEATURES)}),
    "file_leaves_supplied_settings_out": _fetch(
        {"basins": _entry("totals", {**AREA, "settings": {"digest": "abc"}}, features=FEATURES)}
    ),
    "step_inputs_name_roles_of_the_option": _fetch(
        {"rain": _entry("radar", _step("reducer", "sum", inputs={"reference": "other"})), "other": _entry()}
    ),
    "step_leaves_one_role_for_the_main_input": _fetch(
        {"rain": _entry("totals", _step("correction", "difference", inputs={}))}
    ),
    "step_kinds_fit_the_option": _fetch({"daily": _entry("tide_gauges", SUM)}),
    "shared_name_is_qualified": _shared,
    "wanted_result_fits_its_products": _fetch(wanted_results=[_group(products={"other_role": "rain"})]),
    "limit_has_a_bound": _limits(),
    "limit_bounds_in_order": _limits(lower=2, upper=1),
    "period_ends_after_it_starts": _periods(("a", "2024-06-02", "2024-06-01")),
    "period_names_differ": _periods(("a", "2024-06-01", "2024-06-02"), ("a", "2024-06-03", "2024-06-04")),
    "raw_store_is_a_listed_raw_store": _load(fetch=_DEFAULT_FETCH.replace("raw_store: mrms_raw", "raw_store: gone")),
    "compared_store_is_listed": _load(
        fetch=_DEFAULT_FETCH
        + yaml.safe_dump({"comparisons": [{**COMPARISON, "baseline": {"store": "gone", "product": "p"}}]})
    ),
    "listed_store_has_a_root": _load(stores=_DEFAULT_STORES + "  another: derived\n", machine=_DEFAULT_MACHINE),
    "cluster_mode_has_its_settings": _settings(
        {"modes": {"batch_job": {"main_process": {"time": "P1D", "memory": "1 GB"}}}}
    ),
    "machine_names_a_mode": _settings({"modes": {}}),
    "requests_state_a_default": _settings({"modes": {"local": LOCAL}, "requests_per_source": {}}),
}


def test_every_rule_is_broken_by_a_case_and_has_its_text():
    assert set(CASES) == set(rules.RULES)
    for name, item in rules.RULES.items():
        assert item.name == name and item.text and item.file and item.fields


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_broken_rule_refuses_the_file(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    item = rules.RULES[name]
    found: list[str] = []

    def spy(reading: Any) -> Any:
        problems = list(item.check(reading))
        found.extend(message for _, message, _ in problems)
        return problems

    monkeypatch.setitem(rules.RULES, name, item._replace(check=spy))

    with pytest.raises((ValueError, ConfigurationError)) as caught:
        CASES[name](tmp_path)

    assert found
    assert all(message in str(caught.value) for message in found)
