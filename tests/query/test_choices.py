"""Kinds, roles, stations and features checked while the file is read, and options named alone."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from hydro_fetch.product.options import GIVES_PRODUCT, GIVES_RESULT, Kind, load_registry
from hydro_fetch.query.config import FetchConfig
from hydro_fetch.query.entries import find_option, follow_entries

HERE = Path(__file__).parent
REGISTRY_FILE = HERE / "steps_registry.yaml"
REGISTRY = load_registry(REGISTRY_FILE)


def _step(decision: str, option: str, **more: Any) -> dict[str, Any]:
    return {"decision": decision, "option": option, **more}


def _entry(dataset: str = "radar", *steps: dict[str, Any], **more: Any) -> dict[str, Any]:
    quantity = "stage" if dataset == "tide_gauges" else "rain"
    entry: dict[str, Any] = {
        "quantity": quantity,
        "datasets": [dataset],
        "class": "rainfall",
        "timestep": "P1D",
        "steps": list(steps),
    }
    if dataset in ("tide_gauges", "disdrometer"):
        entry["stations"] = [{"agency": "noaa_coops", "id": "8638610"}]
    if dataset == "tide_gauges":
        entry["datum"] = "MLLW"
    entry.update(more)
    return entry


def _from(source: str, *steps: dict[str, Any]) -> dict[str, Any]:
    return {"quantity": "rain", "input": source, "class": "rainfall", "timestep": "P1D", "steps": list(steps)}


def _project(products: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"extent": "full_domain", "products": products, "raw_store": None, "retain_raw": False, **more}


def _problems(data: dict[str, Any], registry=REGISTRY) -> list[tuple[tuple[Any, ...], str]]:
    try:
        FetchConfig.model_validate(data, context=registry)
    except ValidationError as error:
        return [(tuple(item["loc"]), item["msg"]) for item in error.errors()]
    return []


SUM = _step("reducer", "sum")
MEAN = _step("reducer", "mean")
MAX = _step("reducer", "max")
FIRST = _step("reducer", "instantaneous")


# The kind cases of table T3.


def test_a_daily_sum_of_levels_is_refused_naming_entry_reducer_and_kind():
    [(loc, message)] = _problems(_project({"daily": _entry("tide_gauges", SUM)}))

    assert loc == ("products", "daily", "steps", 0)
    for needle in ("'daily'", "reducer=sum", "level at instant"):
        assert needle in message


def test_a_rate_added_to_hours_and_the_hours_to_a_day_is_accepted():
    assert _problems(_project({"hourly": _entry("radar", SUM), "daily": _from("hourly", SUM)})) == []


def test_the_largest_hour_of_an_hourly_amount_is_refused():
    [(loc, message)] = _problems(_project({"hourly": _entry("radar", SUM), "largest": _from("hourly", MAX)}))

    assert loc == ("products", "largest", "steps", 0)
    assert "reducer=max" in message and "amount at period" in message


def test_the_reading_at_the_start_of_the_month_from_daily_means_is_refused():
    data = _project({"daily": _entry("tide_gauges", MEAN), "monthly": _from("daily", FIRST)})

    [(loc, message)] = _problems(data)

    assert loc == ("products", "monthly", "steps", 0)
    assert "level at period" in message


def test_a_sum_of_a_rate_at_an_instant_is_refused_until_a_step_gives_a_period():
    [(_, message)] = _problems(_project({"daily": _entry("disdrometer", SUM)}))
    assert "rate at instant" in message

    assert _problems(_project({"daily": _entry("disdrometer", _step("instant_rate", "hold"), SUM)})) == []


def test_a_step_of_two_inputs_is_checked_with_both():
    difference = _step("correction", "difference", inputs={"reference": "other"})
    fitting = _project({"other": _entry("totals"), "fixed": _entry("totals", difference)})
    assert _problems(fitting) == []

    unfit = _project({"fixed": _entry("totals", difference), "other": _entry("radar")})
    [(_, message)] = _problems(unfit)
    assert "input: amount at period" in message and "reference: rate at period" in message


# Roles, stations, supplied settings and features.


def test_a_role_the_option_does_not_list_is_refused():
    step = _step("reducer", "sum", inputs={"reference": "rain"})

    problems = _problems(_project({"rain": _entry(), "daily": _entry("radar", step)}))

    [(loc, message)] = problems
    assert loc == ("products", "daily", "steps", 0, "inputs", "reference")
    assert "'reference'" in message


@pytest.mark.parametrize("inputs", [{}, {"input": "other", "reference": "other"}], ids=["two-left", "none-left"])
def test_a_step_leaves_exactly_one_role_for_the_main_input(inputs):
    step = _step("correction", "difference", inputs=inputs)

    [(loc, message)] = _problems(_project({"other": _entry("totals"), "fixed": _entry("totals", step)}))

    assert loc == ("products", "fixed", "steps", 0)
    assert "exactly one role" in message


def test_a_dataset_without_a_grid_needs_a_station():
    [(loc, message)] = _problems(_project({"tide": _entry("tide_gauges", stations=None)}))

    assert loc == ("products", "tide")
    assert "'tide_gauges'" in message and "station" in message


def test_a_supplied_setting_stated_in_the_file_is_refused():
    step = _step("feature_value", "area_mean", settings={"digest": "abc"})
    features = {"file": "f.geojson", "name_column": "name", "named_by": "USGS"}

    [(loc, message)] = _problems(_project({"basins": _entry("totals", step, features=features)}))

    assert loc == ("products", "basins", "steps", 0, "settings", "digest")
    assert "'digest'" in message


def test_a_step_for_features_and_a_feature_file_need_each_other():
    step = _step("feature_value", "area_mean")
    features = {"file": "f.geojson", "name_column": "name", "named_by": "USGS"}
    assert _problems(_project({"basins": _entry("totals", step, features=features)})) == []

    [(loc, _)] = _problems(_project({"basins": _entry("totals", step)}))
    assert loc == ("products", "basins", "steps", 0)

    [(loc, _)] = _problems(_project({"basins": _entry("totals", SUM, features=features)}))
    assert loc == ("products", "basins", "features")


def test_wrong_entries_come_in_one_message_with_the_other_faults():
    data = _project(
        {
            "levels": _entry("tide_gauges", SUM),
            "tide": _entry("tide_gauges", stations=None),
            "unknown": _entry("radar", _step("reducer", "median"), SUM),
        },
        mystery=1,
    )

    locs = [loc for loc, _ in _problems(data)]

    assert ("products", "levels", "steps", 0) in locs
    assert ("products", "tide") in locs
    assert ("mystery",) in locs
    # the entry with a refused step is named once, by the step, and passed over
    assert [loc for loc in locs if loc[:2] == ("products", "unknown")] == [("products", "unknown", "steps", 0)]


def test_a_new_option_is_followed_without_a_change_of_code(tmp_path: Path):
    data = yaml.safe_load(REGISTRY_FILE.read_text(encoding="utf-8"))
    options = data["decisions"]["reducer"]["options"]
    options["median"] = {
        **{key: value for key, value in options["max"].items() if key != "datum_from"},
        "kinds": [
            {"accepts": {"input": {"kind": "rate", "time": "period"}}, "gives": {"kind": "rate", "time": "period"}}
        ],
    }
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    registry = load_registry(path)
    median = _step("reducer", "median")

    assert _problems(_project({"daily": _entry("radar", median)}), registry) == []
    [(_, message)] = _problems(_project({"daily": _entry("totals", median)}), registry)
    assert "reducer=median" in message and "amount at period" in message


# What an entry gives.


def test_datum_and_grid_are_followed_through_the_steps():
    coarse = REGISTRY.decisions["regrid"].options["coarse"].result_grid.grid
    assert coarse is not None
    products = {
        "tide": _entry("tide_gauges", MEAN),
        "gridded": _entry("totals", _step("regrid", "coarse")),
        "again": _from("gridded", SUM),
        "fixed": _entry("totals", _step("correction", "difference", inputs={"reference": "gridded"})),
        "hourly": _entry("radar", SUM),
    }

    followed, problems = follow_entries(products, registry=REGISTRY)

    assert problems == []
    assert followed["tide"] == (Kind("level", "period", True), "MLLW", "none")
    assert followed["gridded"].grid == coarse
    assert followed["again"].grid == coarse
    assert followed["fixed"].grid == coarse
    assert followed["hourly"] == (Kind("amount", "period"), None, REGISTRY.datasets["radar"].grid)


# Names alone.


def _shared_name_registry(tmp_path: Path):
    """Two decisions with an option `mean` for a product and `bias` for a result."""
    data = yaml.safe_load(REGISTRY_FILE.read_text(encoding="utf-8"))
    reducer = data["decisions"]["reducer"]
    data["decisions"]["other_reducer"] = {**reducer, "options": {"mean": reducer["options"]["mean"]}}
    result = {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "result",
        "value_version": "1",
        "implementation": "json:dumps",
        "roles": {"of": "one"},
        "kinds": [{"accepts": {"of": "any"}}],
    }
    for name in ("check", "statistic"):
        data["decisions"][name] = {
            "text": "an entry of a test",
            "owner": "fitness",
            "policy": "selection_required",
            "options": {"bias": result},
        }
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_registry(path)


def test_a_name_alone_is_looked_up_among_the_options_of_its_sort(tmp_path: Path):
    registry = _shared_name_registry(tmp_path)

    assert find_option("sum", GIVES_PRODUCT, registry=registry) == ("reducer", "sum")
    assert find_option("sum", GIVES_RESULT, registry=registry) is None
    assert find_option("reducer=mean", GIVES_PRODUCT, registry=registry) == ("reducer", "mean")
    with pytest.raises(ValueError, match="other_reducer=mean or reducer=mean"):
        find_option("mean", GIVES_PRODUCT, registry=registry)


def test_a_name_two_decisions_share_is_refused_in_every_place(tmp_path: Path):
    registry = _shared_name_registry(tmp_path)
    group = {
        "products": {"of": ["rain", "rain"]},
        "periods": "each_month",
        "smallest_share": 0.9,
        "options": [{"option": "bias"}],
        "alignment": {"to": "rain", "method": {"name": "mean"}, "reducer": {"name": "reducer=mean"}},
    }
    comparison = {
        "name": "study",
        "baseline": "rain",
        "variants": ["rain"],
        "periods": {"first": "2024-06-01", "last": "2024-06-30"},
        "measures": [{"measure": "check=bias", "settings": {}}],
        "matching": {"method": {"name": "mean"}, "reducer": "mean", "smallest_share": 0.5},
    }
    data = _project({"rain": _entry()}, wanted_results=[group], comparisons=[comparison])

    problems = dict(_problems(data, registry))

    assert set(problems) == {
        ("wanted_results", 0, "options", 0, "option"),
        ("wanted_results", 0, "alignment", "method", "name"),
        ("comparisons", 0, "matching", "method", "name"),
        ("comparisons", 0, "matching", "reducer"),
    }
    assert "check=bias or statistic=bias" in problems[("wanted_results", 0, "options", 0, "option")]


# The two places that take more.


def test_a_role_takes_a_label_or_a_list_and_a_set_a_name_with_settings():
    group = {"products": {"of": ["rain", "ghost"]}, "periods": "each_month", "smallest_share": 0.9}
    group["options"] = [{"option": "sum"}]

    [(loc, _)] = _problems(_project({"rain": _entry()}, wanted_results=[group]))
    assert loc == ("wanted_results", 0, "products", "of", 1)

    group["products"] = {"of": []}
    [(loc, _)] = _problems(_project({"rain": _entry()}, wanted_results=[group]))
    assert loc == ("wanted_results", 0, "products", "of")


def test_a_method_that_is_neither_a_name_nor_name_with_settings_is_refused_once():
    comparison = {
        "name": "study",
        "baseline": "rain",
        "variants": ["rain"],
        "periods": {"first": "2024-06-01", "last": "2024-06-30"},
        "measures": [{"measure": "bias", "settings": {}}],
        "matching": {"method": 5, "reducer": "mean", "smallest_share": 0.5},
    }

    [(loc, _)] = _problems(_project({"rain": _entry()}, comparisons=[comparison]))

    assert loc == ("comparisons", 0, "matching", "method")
