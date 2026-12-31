"""The fetch.yaml model: form, registry checks, the checks of T2, and the generated schema."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from pydantic import ValidationError

from hydro_fetch.product.options import load_registry
from hydro_fetch.query.config import FetchConfig, NamedPeriodTable, schema_bytes
from hydro_fetch.query.extent import Extent

HERE = Path(__file__).parent
REGISTRY = load_registry(HERE / "registry.yaml")
EXAMPLES = yaml.safe_load((HERE / "examples.yaml").read_text(encoding="utf-8"))["examples"]
SCHEMA = json.loads(schema_bytes())
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())
DIGEST = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "quantity": "rain",
        "datasets": ["radar"],
        "class": "rainfall",
        "timestep": "PT1H",
        "steps": [{"decision": "estimator", "option": "ratio", "settings": {"upper": 20}}],
    }
    entry.update(overrides)
    return entry


def _input_entry(source: str, **overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "quantity": "rain",
        "input": source,
        "class": "rainfall",
        "timestep": "PT1H",
        "steps": [],
    }
    entry.update(overrides)
    return entry


def _comparison(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": "study",
        "baseline": "rain",
        "variants": ["rain"],
        "periods": [{"first": "2024-06-01", "last": "2024-06-30"}],
        "measures": [{"measure": "bias", "settings": {}}],
        "matching": {"method": "nearest", "reducer": "mean", "smallest_share": 0.5},
    }
    item.update(overrides)
    return item


def _project(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "location": {"points": "gages.geojson", "buffer": {"distance": 5, "unit": "km"}},
        "products": {"rain": _entry()},
        "raw_store": None,
        "retain_raw": False,
    }
    data.update(overrides)
    return data


def _validate(data: dict[str, Any]) -> FetchConfig:
    return FetchConfig.model_validate(data, context=REGISTRY)


def _refused(data: dict[str, Any]) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        _validate(data)
    return caught.value


def _locs(error: ValidationError) -> list[tuple[Any, ...]]:
    return [tuple(item["loc"]) for item in error.errors()]


# One pass reports form, registry and cross-reference problems together.


def test_one_file_with_four_errors_is_refused_once_with_all_four_values():
    data = _project()
    data["products"]["rain"]["datasets"] = ["made_up"]
    data["products"]["rain"]["steps"] = [{"decision": "estimator", "option": "median", "settings": {}}]
    data["products"]["rain"]["stations"] = [{"agency": "usgs", "id": "1"}]
    data["products"]["rain"]["colour"] = "blue"

    error = _refused(data)

    assert sorted(_locs(error)) == sorted(
        [
            ("products", "rain", "datasets"),
            ("products", "rain", "steps", 0),
            ("products", "rain", "stations", 0, "agency"),
            ("products", "rain", "colour"),
        ]
    )
    text = str(error)
    for value in ("made_up", "median", "usgs", "blue"):
        assert repr(value) in text


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        (lambda d: d["products"]["rain"].update(datasets=["made_up"]), "made_up"),
        (lambda d: d["products"]["rain"].update(datasets=["forecast"]), "forecast"),
        (lambda d: d["products"]["rain"].update(steps=[{"decision": "unheard_of", "option": "x"}]), "unheard_of"),
        (lambda d: d["products"]["rain"].update(steps=[{"decision": "estimator", "option": "median"}]), "median"),
        (lambda d: d["products"]["rain"].update(steps=[{"decision": "estimator", "option": "quantile"}]), "quantile"),
        (lambda d: d["products"]["rain"].update(steps=[{"decision": "estimator"}]), "selection is required"),
        (
            lambda d: d["products"]["rain"].update(
                steps=[{"decision": "estimator", "option": "ratio", "settings": {}}]
            ),
            "upper",
        ),
        (
            lambda d: d["products"]["rain"].update(
                steps=[{"decision": "estimator", "option": "ratio", "settings": {"upper": 20, "lower": 3}}]
            ),
            "lower",
        ),
        (
            lambda d: d["products"]["rain"].update(
                steps=[{"decision": "estimator", "option": "ratio", "settings": {"upper": "high"}}]
            ),
            "high",
        ),
        (lambda d: d["products"]["rain"].update(stations=[{"agency": "usgs", "id": "1"}]), "usgs"),
        (lambda d: d.update(lost_days=[{"dataset": "made_up", "day": "2024-06-01"}]), "made_up"),
    ],
    ids=[
        "unknown-dataset",
        "unsupported-dataset",
        "unknown-decision",
        "unknown-option",
        "unsupported-option",
        "no-selection",
        "missing-contested-setting",
        "unknown-setting",
        "wrong-setting-type",
        "unknown-agency",
        "unknown-lost-dataset",
    ],
)
def test_a_plan_refusal_is_refused_with_the_value_received(change, needle):
    data = _project()
    change(data)
    error = _refused(data)
    assert needle in str(error)


def test_a_named_default_applies_when_the_option_is_left_out():
    config = _validate(_project(products={"rain": _entry(steps=[{"decision": "fill"}])}))
    assert config.products["rain"].steps[0].option is None


# The datum rule and the facts of a quantity from the registry.


def _level_project(**entry_overrides: Any) -> dict[str, Any]:
    entry = _entry(
        quantity="stage",
        datasets=["radar"],
        stations=[{"agency": "noaa_coops", "id": "8638610"}],
        **entry_overrides,
    )
    return _project(products={"level": entry}, location=None)


def test_the_level_dataset_lists_both_classes():
    assert set(REGISTRY.datasets["radar"].classes) == {"time_series", "grid"}


@pytest.mark.parametrize("datum", [None, "", "  ", "none", "None", "null", "unknown"], ids=lambda v: repr(v))
def test_a_water_level_without_a_datum_is_refused(datum):
    entry_overrides = {} if datum is None else {"datum": datum}
    error = _refused(_level_project(**entry_overrides))
    assert any("datum is required" in item["msg"] for item in error.errors())


def test_a_water_level_with_a_datum_is_accepted():
    config = _validate(_level_project(datum="MLLW"))
    assert config.products["level"].datum == "MLLW"


@pytest.mark.parametrize("datum", ["NAVD88", "MHHW"])
def test_a_datum_in_capitals_and_digits_is_read(datum):
    assert _validate(_level_project(datum=datum)).products["level"].datum == datum


def test_a_datum_in_lower_case_is_refused_by_form():
    error = _refused(_level_project(datum="mllw"))
    assert any("datum" in tuple(item["loc"]) for item in error.errors())


def test_rainfall_from_station_gages_needs_no_datum():
    data = _project(
        location=None,
        products={
            "rain": _entry(
                quantity="rain",
                datasets=["gauges"],
                stations=[{"agency": "noaa_coops", "id": "8638610"}],
            )
        },
    )
    assert _validate(data).products["rain"].datum is None


def test_rainfall_from_station_gages_is_refused_with_a_datum():
    data = _project(
        location=None,
        products={
            "rain": _entry(
                quantity="rain",
                datasets=["gauges"],
                stations=[{"agency": "noaa_coops", "id": "8638610"}],
                datum="MLLW",
            )
        },
    )
    error = _refused(data)
    assert any("datum is refused" in item["msg"] for item in error.errors())


# The checks of T2.


def test_x1_an_entry_has_exactly_one_of_datasets_and_input():
    both = _project(products={"rain": _entry(), "copy": _entry(input="rain")})
    assert any("exactly one of datasets and input" in item["msg"] for item in _refused(both).errors())

    neither = _project(products={"rain": _entry(datasets=None)})
    assert any("exactly one of datasets and input" in item["msg"] for item in _refused(neither).errors())


def test_x2_an_entry_that_starts_from_input_states_no_datum():
    products = {"rain": _entry(), "copy": _input_entry("rain")}
    assert _validate(_project(products=products)).products["copy"].input == "rain"

    products["copy"]["datum"] = "MLLW"
    error = _refused(_project(products=products))
    assert any("states no datum" in item["msg"] for item in error.errors())


def test_x3_an_entry_without_stations_needs_a_location_unless_full_domain():
    no_location = _project(location=None)
    assert any("needs a location" in item["msg"] for item in _refused(no_location).errors())

    full_domain = _project(location=None, extent=Extent.full_domain.value)
    assert _validate(full_domain).products["rain"].stations is None

    with_stations = _project(
        location=None,
        products={
            "rain": _entry(
                quantity="rain",
                datasets=["gauges"],
                stations=[{"agency": "noaa_coops", "id": "8638610"}],
            )
        },
    )
    assert _validate(with_stations).products["rain"].stations is not None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(time={"first": "2024-06-30", "last": "2024-06-01"}),
        lambda d: d.update(excluded_periods=[{"product": "rain", "first": "2024-06-30", "last": "2024-06-01"}]),
        lambda d: d.update(comparisons=[_comparison(periods=[{"first": "2024-06-30", "last": "2024-06-01"}])]),
    ],
    ids=["time", "excluded_periods", "comparisons"],
)
def test_x4_first_is_not_after_last(mutate):
    data = _project()
    mutate(data)
    error = _refused(data)
    assert any("is after" in item["msg"] for item in error.errors())


def test_x4_first_equal_to_last_is_accepted():
    data = _project(
        time={"first": "2024-06-01", "last": "2024-06-01"},
        excluded_periods=[{"product": "rain", "first": "2024-06-01", "last": "2024-06-01"}],
        comparisons=[_comparison(periods={"first": "2024-06-01", "last": "2024-06-01"})],
    )
    assert _validate(data).time is not None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(products={"rain": _entry(), "copy": _input_entry("ghost")}),
        lambda d: d.update(
            products={"rain": _entry(steps=[{"decision": "merge", "option": "pair", "inputs": {"second": "ghost"}}])}
        ),
        lambda d: d.update(excluded_periods=[{"product": "ghost", "first": "2024-06-01", "last": "2024-06-02"}]),
        lambda d: d.update(deliveries=[{"product": "ghost", "form": "csv", "settings": {}}]),
        lambda d: d.update(comparisons=[_comparison(baseline="ghost")]),
        lambda d: d.update(comparisons=[_comparison(variants=["ghost"])]),
        lambda d: d.update(comparisons=[_comparison(yardstick="ghost")]),
    ],
    ids=["input", "step-input", "excluded-product", "delivery-product", "baseline", "variant", "yardstick"],
)
def test_x5_every_label_named_is_an_entry(mutate):
    data = _project()
    mutate(data)
    error = _refused(data)
    assert any("unknown" in item["msg"] or "label" in item["msg"] for item in error.errors())
    assert "ghost" in str(error)


def test_x6_no_entry_reaches_itself_through_its_inputs():
    products = {"left": _input_entry("right"), "right": _input_entry("left")}
    error = _refused(_project(extent=Extent.full_domain.value, products=products))
    assert any("reaches itself" in item["msg"] for item in error.errors())


def test_x7_an_excluded_period_has_exactly_one_of_dataset_and_product():
    both = _project(
        excluded_periods=[{"dataset": "radar", "product": "rain", "first": "2024-06-01", "last": "2024-06-02"}]
    )
    assert any("exactly one of dataset and product" in item["msg"] for item in _refused(both).errors())

    neither = _project(excluded_periods=[{"first": "2024-06-01", "last": "2024-06-02"}])
    assert any("exactly one of dataset and product" in item["msg"] for item in _refused(neither).errors())

    by_dataset = _project(excluded_periods=[{"dataset": "radar", "first": "2024-06-01", "last": "2024-06-02"}])
    assert _validate(by_dataset).excluded_periods[0].dataset == "radar"

    by_product = _project(excluded_periods=[{"product": "rain", "first": "2024-06-01", "last": "2024-06-02"}])
    assert _validate(by_product).excluded_periods[0].product == "rain"


def test_x8_two_comparisons_do_not_share_a_name():
    distinct = _project(comparisons=[_comparison(name="first"), _comparison(name="second")])
    assert len(_validate(distinct).comparisons) == 2

    repeated = _project(comparisons=[_comparison(name="study"), _comparison(name="study")])
    error = _refused(repeated)
    assert any("stands twice" in item["msg"] for item in error.errors())


def test_x9_raw_store_is_stated_when_an_entry_names_a_dataset():
    omitted = _project()
    del omitted["raw_store"]
    error = _refused(omitted)
    assert any(tuple(item["loc"]) == ("raw_store",) for item in error.errors())

    stated_null = _project(raw_store=None)
    assert _validate(stated_null).raw_store is None


def test_x10_stores_file_is_stated_when_a_store_is_named():
    raw_store_only = _project(raw_store="mrms_raw")
    assert any(tuple(item["loc"]) == ("stores_file",) for item in _refused(raw_store_only).errors())

    comparison_store = _project(
        raw_store=None,
        comparisons=[_comparison(variants=[{"store": "other_store", "product": "hydro"}])],
    )
    assert any(tuple(item["loc"]) == ("stores_file",) for item in _refused(comparison_store).errors())

    declared = _project(
        raw_store="mrms_raw",
        stores_file="stores.yaml",
        comparisons=[_comparison(yardstick={"store": "other_store", "product": "hydro"})],
    )
    assert _validate(declared).stores_file == "stores.yaml"

    labels_only = _project(raw_store=None, comparisons=[_comparison()])
    assert _validate(labels_only).stores_file is None


# Every place of T1.


def test_location_points_need_a_buffer_and_a_polygon_may_carry_one():
    polygon = _project(location={"polygon": "watershed.geojson"})
    assert _validate(polygon).location is not None

    polygon_buffer = _project(location={"polygon": "watershed.geojson", "buffer": {"distance": 2, "unit": "degrees"}})
    assert _validate(polygon_buffer).location is not None

    points_no_buffer = _project(location={"points": "gages.geojson"})
    assert _refused(points_no_buffer)

    both = _project(
        location={"points": "gages.geojson", "polygon": "watershed.geojson", "buffer": {"distance": 1, "unit": "km"}}
    )
    assert _refused(both)

    negative = _project(location={"points": "gages.geojson", "buffer": {"distance": -1, "unit": "km"}})
    assert _refused(negative)

    unknown_unit = _project(location={"points": "gages.geojson", "buffer": {"distance": 1, "unit": "miles"}})
    assert _refused(unknown_unit)


@pytest.mark.parametrize("extent", [member.value for member in Extent])
def test_each_extent_name_is_accepted(extent: str):
    assert _validate(_project(extent=extent)).extent is Extent(extent)


def test_an_unknown_extent_name_is_refused():
    assert _refused(_project(extent="bbox"))


@pytest.mark.parametrize(
    ("time", "expected"),
    [
        (None, (None, None)),
        ({"first": "2024-06-01"}, (date(2024, 6, 1), None)),
        ({"last": "2024-06-30"}, (None, date(2024, 6, 30))),
    ],
    ids=["left-out", "first-only", "last-only"],
)
def test_time_and_each_of_its_days_are_optional(time, expected):
    data = _project()
    if time is not None:
        data["time"] = time
    declared = _validate(data).time
    if time is None:
        assert declared is None
    else:
        assert (declared.first, declared.last) == expected


def test_an_impossible_date_and_a_datetime_are_refused_by_form():
    assert _refused(_project(time={"first": "2024-13-40", "last": "2024-06-30"}))
    assert _refused(_project(time={"first": "2024-06-01T00:00:00", "last": "2024-06-30"}))


@pytest.mark.parametrize("field", ["quantity", "class", "timestep", "steps"])
def test_every_required_entry_field_is_refused_when_missing(field: str):
    data = _project()
    del data["products"]["rain"][field]
    error = _refused(data)
    assert ("products", "rain", field) in _locs(error)


def test_classes_are_the_product_class_and_are_not_a_python_keyword():
    config = _validate(_project(products={"rain": _entry()}, accepted_changes=[]))
    assert config.products["rain"].class_ == "rainfall"


def test_a_step_names_a_decision_and_may_leave_out_option_settings_and_inputs():
    step = {"decision": "fill"}
    config = _validate(_project(products={"rain": _entry(steps=[step])}))
    assert config.products["rain"].steps[0].settings == {}
    assert config.products["rain"].steps[0].inputs == {}


def test_a_step_input_maps_a_role_to_a_label():
    products = {
        "rain": _entry(steps=[{"decision": "merge", "option": "pair", "inputs": {"second": "extra"}}]),
        "extra": _entry(quantity="rain", datasets=["gauges"], steps=[], stations=[{"agency": "noaa_coops", "id": "1"}]),
    }
    data = _project(products=products)
    assert _validate(data).products["rain"].steps[0].inputs == {"second": "extra"}


def test_a_station_needs_an_agency_and_an_id():
    missing_id = _project(products={"rain": _entry(stations=[{"agency": "noaa_coops"}])})
    assert ("products", "rain", "stations", 0, "id") in _locs(_refused(missing_id))

    missing_agency = _project(products={"rain": _entry(stations=[{"id": "1"}])})
    assert ("products", "rain", "stations", 0, "agency") in _locs(_refused(missing_agency))


def test_features_are_optional_and_need_all_three_fields():
    with_features = _project(
        products={
            "rain": _entry(
                steps=[{"decision": "feature_value", "option": "point"}],
                features={"file": "f.geojson", "name_column": "name", "named_by": "USGS"},
            )
        }
    )
    assert _validate(with_features).products["rain"].features is not None

    for missing in ("file", "name_column", "named_by"):
        features = {"file": "f.geojson", "name_column": "name", "named_by": "USGS"}
        del features[missing]
        error = _refused(_project(products={"rain": _entry(features=features)}))
        assert ("products", "rain", "features", missing) in _locs(error)
        assert "rain" in str(error)


def test_lost_days_are_empty_when_left_out_and_read_when_stated():
    assert _validate(_project()).lost_days == []

    config = _validate(_project(lost_days=[{"dataset": "radar", "day": "2024-06-02"}]))
    assert config.lost_days[0].dataset == "radar"
    assert config.lost_days[0].day == date(2024, 6, 2)


def test_a_quoted_and_an_unquoted_date_give_the_same_day():
    quoted = _validate(_project(lost_days=[{"dataset": "radar", "day": "2024-06-02"}]))
    unquoted = _validate(_project(lost_days=[{"dataset": "radar", "day": date(2024, 6, 2)}]))
    assert quoted.lost_days == unquoted.lost_days


@pytest.mark.parametrize(
    "lost_day",
    [
        {"day": "2024-06-02"},
        {"dataset": "radar"},
        {"dataset": "radar", "day": "not-a-day"},
    ],
    ids=["no-dataset", "no-day", "bad-day"],
)
def test_a_lost_day_missing_a_field_or_with_a_bad_day_is_refused(lost_day):
    error = _refused(_project(lost_days=[lost_day]))
    assert ("lost_days", 0) in [loc[:2] for loc in _locs(error)]


def test_an_unknown_lost_dataset_is_refused_with_the_other_problems():
    data = _project(lost_days=[{"dataset": "made_up", "day": "2024-06-02"}])
    data["products"]["rain"]["steps"] = [{"decision": "estimator", "option": "median"}]
    error = _refused(data)
    locs = _locs(error)
    assert ("lost_days", 0, "dataset") in locs
    assert ("products", "rain", "steps", 0) in locs


def test_excluded_periods_are_optional_and_hold_a_dataset_or_a_product():
    data = _project(excluded_periods=[{"dataset": "radar", "first": "2024-06-01", "last": "2024-06-02"}])
    assert _validate(data).excluded_periods[0].dataset == "radar"

    missing_last = _project(excluded_periods=[{"dataset": "radar", "first": "2024-06-01"}])
    assert ("excluded_periods", 0, "last") in _locs(_refused(missing_last))


def test_deliveries_hold_a_product_a_form_and_a_settings_mapping():
    data = _project(deliveries=[{"product": "rain", "form": "csv", "settings": {"delimiter": ","}}])
    assert _validate(data).deliveries[0].form == "csv"

    not_mapping = _project(deliveries=[{"product": "rain", "form": "csv", "settings": "none"}])
    assert ("deliveries", 0, "settings") in _locs(_refused(not_mapping))

    missing_form = _project(deliveries=[{"product": "rain", "settings": {}}])
    assert ("deliveries", 0, "form") in _locs(_refused(missing_form))


def test_a_comparison_holds_its_products_periods_measures_and_matching():
    data = _project(
        comparisons=[
            _comparison(
                yardstick={"store": "other_store", "product": "hydro"},
                periods={"first": "2024-06-01", "last": "2024-06-30"},
            )
        ],
        stores_file="stores.yaml",
    )
    config = _validate(data)
    assert config.comparisons[0].yardstick is not None
    assert config.comparisons[0].matching.reducer == "mean"

    empty_variants = _project(comparisons=[_comparison(variants=[])])
    assert any(loc[:2] == ("comparisons", 0) for loc in _locs(_refused(empty_variants)))

    missing_matching = _project(comparisons=[_comparison()])
    del missing_matching["comparisons"][0]["matching"]
    assert ("comparisons", 0, "matching") in _locs(_refused(missing_matching))

    missing_setting = _project(comparisons=[_comparison(measures=[{"measure": "bias"}])])
    assert ("comparisons", 0, "measures", 0, "settings") in _locs(_refused(missing_setting))


def test_accepted_changes_hold_sha256_digests():
    assert _validate(_project(accepted_changes=[DIGEST])).accepted_changes == [DIGEST]
    assert _validate(_project()).accepted_changes == []
    assert _refused(_project(accepted_changes=["not-a-digest"]))


def test_raw_store_is_a_name_or_null_and_stores_file_ends_in_stores_yaml():
    named = _project(raw_store="mrms_raw", stores_file="domain/project/stores.yaml")
    assert _validate(named).raw_store == "mrms_raw"

    bad_stores_file = _project(raw_store=None, stores_file="other.yaml")
    assert ("stores_file",) in _locs(_refused(bad_stores_file))


def test_retain_raw_is_required_and_a_boolean():
    assert _validate(_project(retain_raw=True)).retain_raw is True
    assert _refused(_project(retain_raw="true"))
    data = _project()
    del data["retain_raw"]
    assert ("retain_raw",) in _locs(_refused(data))


def test_products_must_hold_at_least_one_entry():
    error = _refused(_project(products={}))
    assert ("products",) in _locs(error)


@pytest.mark.parametrize(
    "data",
    [
        _project(mystery=1),
        _project(location={"points": "g.geojson", "buffer": {"distance": 1, "unit": "km"}, "mystery": 1}),
        _project(location={"points": "g.geojson", "buffer": {"distance": 1, "unit": "km", "mystery": 1}}),
        _project(products={"rain": _entry(mystery=1)}),
        _project(products={"rain": _entry(steps=[{"decision": "fill", "mystery": 1}])}),
        _project(products={"rain": _entry(stations=[{"agency": "noaa_coops", "id": "1", "mystery": 1}])}),
        _project(products={"rain": _entry(features={"file": "f", "name_column": "n", "named_by": "u", "mystery": 1})}),
        _project(lost_days=[{"dataset": "radar", "day": "2024-06-01", "mystery": 1}]),
        _project(excluded_periods=[{"dataset": "radar", "first": "2024-06-01", "last": "2024-06-02", "mystery": 1}]),
        _project(deliveries=[{"product": "rain", "form": "csv", "settings": {}, "mystery": 1}]),
        _project(
            comparisons=[_comparison(mystery=1)],
            raw_store=None,
        ),
        _project(comparisons=[_comparison(measures=[{"measure": "bias", "settings": {}, "mystery": 1}])]),
        _project(
            comparisons=[_comparison(matching={"method": "m", "reducer": "r", "smallest_share": 0.5, "mystery": 1})]
        ),
    ],
    ids=[
        "top",
        "location",
        "buffer",
        "entry",
        "step",
        "station",
        "features",
        "lost-day",
        "excluded-period",
        "delivery",
        "comparison",
        "measure",
        "matching",
    ],
)
def test_an_unknown_key_is_refused_everywhere(data):
    assert _refused(data)


# Wanted results.


def _group(**overrides: Any) -> dict[str, Any]:
    group: dict[str, Any] = {
        "products": {"of": "rain"},
        "periods": "each_month",
        "smallest_share": 0.9,
        "options": [
            {"option": "sum", "limits": {"lower": 0}},
            {"option": "wet_days", "settings": {"threshold": 1}},
            {"option": "dry_spell", "limits": {"lower": 1, "upper": 9}},
        ],
    }
    group.update(overrides)
    return group


def test_a_group_is_read_as_one_wanted_result_per_option():
    results = _validate(_project(wanted_results=[_group()])).results

    assert [item.option for item in results] == ["sum", "wet_days", "dry_spell"]
    assert {(item.products["of"], item.periods, item.smallest_share) for item in results} == {
        ("rain", "each_month", 0.9)
    }
    assert results[1].settings == {"threshold": 1} and results[1].limits is None
    assert results[2].limits.upper == 9


def test_a_project_without_wanted_results_and_flags_has_empty_ones():
    config = _validate(_project())

    assert (config.results, config.excluded_periods, config.quality_flags) == ([], [], {})


@pytest.mark.parametrize("name", ["other", "data/rain.nc", "my_store"])
def test_a_role_that_names_no_entry_is_refused_with_group_role_and_name(name):
    error = _refused(_project(wanted_results=[_group(products={"reference": name})]))

    assert ("wanted_results", 0, "products", "reference") in _locs(error)
    assert f"group 0, role 'reference': {name!r}" in str(error)


@pytest.mark.parametrize("limits", [{}, {"lower": 2, "upper": 1}, {"lower": "low"}])
def test_a_bad_limit_is_refused(limits):
    error = _refused(_project(wanted_results=[_group(options=[{"option": "sum", "limits": limits}])]))

    assert any(loc[:5] == ("wanted_results", 0, "options", 0, "limits") for loc in _locs(error))


def test_unknown_names_in_periods_and_wanted_results_stand_in_one_message():
    data = _project(
        excluded_periods=[{"dataset": "made_up", "first": "2024-06-01", "last": "2024-06-02"}],
        wanted_results=[_group(periods="weekly")],
    )

    assert {loc[0] for loc in _locs(_refused(data))} == {"excluded_periods", "wanted_results"}


def test_a_named_period_table_accepts_overlap_and_refuses_bad_rows():
    row = {"name": "a", "start": "2024-06-01", "end": "2024-06-03"}
    NamedPeriodTable.model_validate({"periods": [row, {**row, "name": "b", "start": "2024-06-02T12:00Z"}]})

    for rows in ([row, row], [{**row, "start": "no time"}], [{**row, "end": "2024-05-01"}]):
        with pytest.raises(ValidationError):
            NamedPeriodTable.model_validate({"periods": rows})


def test_a_group_states_two_periods_for_all_its_results():
    results = _validate(_project(wanted_results=[_group(periods=["each_year", "month_of_year"])])).results

    assert [item.periods for item in results] == [["each_year", "month_of_year"]] * 3


def test_empty_periods_are_refused():
    assert _refused(_project(wanted_results=[_group(periods=[])]))
    assert _refused(_project(comparisons=[_comparison(periods=[])]))


def test_a_named_period_table_names_a_reversed_row_and_a_repeated_name_together():
    rows = [
        {"name": "a", "start": "2024-06-02", "end": "2024-06-01"},
        {"name": "a", "start": "2024-06-01", "end": "2024-06-02"},
    ]

    with pytest.raises(ValidationError) as caught:
        NamedPeriodTable.model_validate({"periods": rows})

    assert "ends before it starts" in str(caught.value) and "stand twice" in str(caught.value)


# The generated schema and the examples.


def test_the_committed_schema_is_the_bytes_the_model_gives():
    committed = (HERE / "fetch.schema.json").read_bytes()
    assert schema_bytes() == committed, (
        "the model gives other bytes: run `python -m hydro_fetch.query.config > tests/query/fetch.schema.json` "
        "and commit the same bytes as schemas/fetch.schema.json in the estate"
    )


def test_the_command_prints_the_committed_schema():
    root = HERE.parent.parent
    completed = subprocess.run(
        [sys.executable, "-m", "hydro_fetch.query.config"],
        cwd=root,
        env={**os.environ, "PYTHONPATH": "src"},
        capture_output=True,
        check=True,
    )
    assert completed.stdout == (HERE / "fetch.schema.json").read_bytes()


def _agreement(example: dict[str, Any]) -> tuple[str | None, list[str]]:
    data = example["data"]
    try:
        FetchConfig.model_validate(data)
        model_error = None
    except ValidationError as exc:
        model_error = str(exc)
    schema_errors = [item.message for item in VALIDATOR.iter_errors(data)]
    return model_error, schema_errors


@pytest.mark.parametrize("example", EXAMPLES, ids=[example["name"] for example in EXAMPLES])
def test_an_example_agrees_with_the_model_and_the_schema(example):
    model_error, schema_errors = _agreement(example)
    expect = example["expect"]
    if expect == "accepted":
        assert model_error is None, model_error
        assert not schema_errors, schema_errors
    elif expect == "refused-form":
        assert model_error is not None
        assert schema_errors
    else:
        assert model_error is not None
        assert not schema_errors, schema_errors


def test_the_t2_exceptions_are_measured_and_every_row_has_an_example():
    exceptions: set[str] = set()
    rows: set[str] = set()
    for example in EXAMPLES:
        model_error, schema_errors = _agreement(example)
        assert not (model_error is None and schema_errors), example["name"]
        if model_error is not None and not schema_errors:
            exceptions.add(example["name"])
            if example["expect"] == "refused-t2":
                rows.add(example["row"])
    declared = {example["name"] for example in EXAMPLES if example["expect"] == "refused-t2"}
    assert exceptions == declared
    assert rows == {f"X{number}" for number in range(1, 11)}


def test_a_second_fault_of_one_object_does_not_hide_the_first():
    data = _project(
        wanted_results=[_group(options=[{"option": "sum", "limits": {"lower": 2, "upper": 1, "mystery": 1}}])]
    )
    data["products"]["rain"]["steps"] = [{"decision": "estimator", "option": "median", "mystery": 1}]
    data["products"]["bare"] = _entry(datasets=["made_up"])
    del data["products"]["bare"]["quantity"]

    text = str(_refused(data))

    for needle in ("lies above upper bound", "median", "made_up", "mystery"):
        assert needle in text
