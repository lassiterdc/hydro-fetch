"""Tests of the features fact, the supplied setting and the margins of one role."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.product.options import (
    Features,
    OptionRefused,
    RegistryError,
    days_read,
    load_registry,
    margin_cells,
    margin_days,
    resolve,
)

DIGEST = {"text": "an entry of a test", "type": "str", "supplied": True}
SPAN = (date(2024, 7, 10), date(2024, 7, 20))


def _option(**changes: Any) -> dict[str, Any]:
    fact = {"kind": "amount", "time": "period"}
    option: dict[str, Any] = {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "product",
        "value_version": "1",
        "implementation": "json:dumps",
        "window_dependence": {"temporal": "independent", "spatial": "independent"},
        "margins": {"input": {"cells": 0, "days_before": 0, "days_after": 0}},
        "result_grid": "none",
        "kinds": [{"accepts": {"input": fact}, "gives": fact}],
    }
    option.update(changes)
    return option


def _featured(cells: str = "holds_point", **changes: Any) -> dict[str, Any]:
    return _option(**{"features": {"cells": cells, "setting": "digest"}, "settings": {"digest": DIGEST}, **changes})


def _two_roles() -> dict[str, Any]:
    fact = {"kind": "amount", "time": "period"}
    return _option(
        margins={
            "main": {"cells": "width", "days_before": 1, "days_after": "after"},
            "reference": {"cells": 0, "whole_period": "P1M"},
        },
        kinds=[{"accepts": {"main": fact, "reference": fact}, "gives": fact}],
        settings={
            "width": {"text": "an entry of a test", "type": "int", "default": 2, "ground": "a count"},
            "after": {"text": "an entry of a test", "type": "int", "contested": {"values": [2, 3]}},
        },
    )


def _load(tmp_path: Path, **options: dict[str, Any]) -> Any:
    shipped = load_registry()
    document = {
        "decisions": {
            "reducer": {
                "text": "an entry of a test",
                "owner": "test",
                "policy": "selection_required",
                "options": options,
            }
        },
        "datasets": {},
        "shared": {
            "value_version": "1",
            "libraries": {name: list(versions) for name, versions in shipped.shared.libraries.items()},
        },
        "units": dict(shipped.units),
    }
    path = tmp_path / "options.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return load_registry(path)


@pytest.mark.parametrize("cells", ["holds_point", "shares_ground"])
def test_the_features_fact_and_the_supplied_setting_read_back(tmp_path, cells):
    option = _load(tmp_path, over=_featured(cells)).decisions["reducer"].options["over"]
    assert option.features == Features(cells, "digest")
    assert option.settings["digest"].supplied
    assert not option.settings["digest"].contested
    assert option.settings["digest"].default is None


@pytest.mark.parametrize(
    "option",
    [
        _featured(settings={}),
        _featured(
            settings={"digest": {"text": "an entry of a test", "type": "str", "default": "a", "ground": "settled"}}
        ),
        _featured(settings={"digest": {"text": "an entry of a test", "type": "str", "contested": {"values": ["a"]}}}),
        _featured("touches"),
        _featured(features={"cells": "holds_point"}),
        _featured(settings={"digest": {**DIGEST, "default": "a"}}),
        _featured(settings={"digest": {**DIGEST, "contested": {"values": ["a"]}}}),
        _featured(settings={"digest": {"text": "an entry of a test", "type": "int", "supplied": True}}),
        _featured(settings={"digest": {"text": "an entry of a test", "type": "str", "supplied": False}}),
    ],
    ids=[
        "no-setting",
        "settled-setting",
        "contested-setting",
        "unknown-cells",
        "setting-not-named",
        "supplied-with-default",
        "supplied-with-values",
        "supplied-number",
        "supplied-false",
    ],
)
def test_a_wrong_features_fact_or_supplied_setting_is_refused_at_loading(tmp_path, option):
    with pytest.raises(RegistryError, match=r"reducer\.options\.over"):
        _load(tmp_path, over=option)


def test_a_given_supplied_setting_stands_in_the_step_and_its_key(tmp_path):
    registry = _load(tmp_path, over=_featured())
    absent = resolve("reducer", "over", registry=registry)
    first = resolve("reducer", "over", {"digest": "abc"}, registry=registry)
    second = resolve("reducer", "over", {"digest": "def"}, registry=registry)
    assert absent.settings == {}
    assert first.settings == {"digest": "abc"}
    assert len({absent.key, first.key, second.key}) == 3
    with pytest.raises(OptionRefused, match="digest"):
        resolve("reducer", "over", {"digest": 3}, registry=registry)


def test_a_margin_naming_a_supplied_setting_that_is_left_out_is_refused(tmp_path):
    option = _option(margins={"input": {"cells": 0, "whole_period": "step"}}, settings={"step": DIGEST})
    registry = _load(tmp_path, over=option)
    with pytest.raises(OptionRefused, match="has no value"):
        margin_days(resolve("reducer", "over", registry=registry), "input", SPAN, registry=registry)
    given = resolve("reducer", "over", {"step": "P1Y"}, registry=registry)
    assert margin_days(given, "input", SPAN, registry=registry) == (date(2024, 1, 1), date(2024, 12, 31))


def test_the_margins_of_two_roles_come_back_apart_and_days_read_covers_both(tmp_path):
    registry = _load(tmp_path, pair=_two_roles())
    step = resolve("reducer", "pair", {"after": 3}, registry=registry)
    assert margin_days(step, "main", SPAN, registry=registry) == (date(2024, 7, 9), date(2024, 7, 23))
    assert margin_days(step, "reference", SPAN, registry=registry) == (date(2024, 7, 1), date(2024, 7, 31))
    assert margin_cells(step, "main", registry=registry) == 2
    assert margin_cells(step, "reference", registry=registry) == 0
    assert days_read([step], SPAN, registry=registry) == (date(2024, 7, 1), date(2024, 7, 31))


def test_the_margin_of_the_input_entry_applies_to_the_source_role(tmp_path):
    option = _option(margins={"input": {"cells": 1, "days_before": 1, "days_after": 0}})
    registry = _load(tmp_path, over=option)
    step = resolve("reducer", "over", registry=registry)
    assert margin_cells(step, "source", registry=registry) == 1
    assert margin_days(step, "source", SPAN, registry=registry) == (date(2024, 7, 9), date(2024, 7, 20))


@pytest.mark.parametrize("reader", [margin_cells, lambda step, role, **kw: margin_days(step, role, SPAN, **kw)])
def test_a_role_the_option_states_no_margin_for_is_refused(tmp_path, reader):
    registry = _load(tmp_path, pair=_two_roles())
    step = resolve("reducer", "pair", {"after": 3}, registry=registry)
    with pytest.raises(OptionRefused, match="states no margin"):
        reader(step, "source", registry=registry)
