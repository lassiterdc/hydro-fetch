"""The expansion of a product entry into its datasets and ordered steps, and circles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hydro_fetch.product.options import load_registry
from hydro_fetch.query.config import FetchConfig
from hydro_fetch.query.entries import expand
from hydro_fetch.query.extent import Extent

REGISTRY = load_registry(Path(__file__).with_name("registry.yaml"))

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "quantity": "rain",
        "class": "rainfall",
        "timestep": "PT2M",
        "steps": [],
    }
    entry.update(overrides)
    return entry


def _config(products: dict[str, Any]) -> FetchConfig:
    data = {
        "extent": Extent.full_domain.value,
        "products": products,
        "raw_store": None,
        "retain_raw": False,
    }
    return FetchConfig.model_validate(data, context=REGISTRY)


def _ratio(upper: float, **overrides: Any) -> dict[str, Any]:
    step: dict[str, Any] = {
        "decision": "estimator",
        "option": "ratio",
        "settings": {"upper": upper},
    }
    step.update(overrides)
    return step


def _merge(second: str) -> dict[str, Any]:
    return {"decision": "merge", "option": "pair", "inputs": {"second": second}}


def test_a_corrected_entry_takes_the_steps_of_its_inputs_first():
    products = {
        "radar_rain": _entry(
            datasets=["radar"],
            steps=[_ratio(20)],
        ),
        "gauge_rain": _entry(
            datasets=["gauges"],
            steps=[{"decision": "fill"}],
        ),
        "corrected": _entry(
            input="radar_rain",
            steps=[
                {"decision": "fill"},
                _merge("gauge_rain"),
            ],
        ),
    }

    config = _config(products)
    expansion = expand(config.products, "corrected", registry=REGISTRY)

    assert expansion.datasets == ("radar", "gauges")
    assert [step.decision for step in expansion.steps] == ["estimator", "fill", "fill", "merge"]
    assert [step.produces for step in expansion.steps] == [
        ("radar_rain",),
        ("corrected",),
        ("gauge_rain",),
        ("corrected",),
    ]
    assert expansion.steps[0].option == "ratio"
    assert expansion.steps[0].settings == {"upper": 20.0, "count": 1}
    assert expansion.steps[1].option == "missing"
    assert expansion.steps[1].settings == {}
    assert expansion.steps[3].inputs == {"second": ("gauge_rain",)}


def test_the_steps_of_a_step_input_come_before_the_step_that_uses_it():
    products = {
        "radar_rain": _entry(datasets=["radar"], steps=[]),
        "gauge_rain": _entry(datasets=["gauges"], steps=[{"decision": "fill"}]),
        "corrected": _entry(
            input="radar_rain",
            steps=[_merge("gauge_rain")],
        ),
    }

    steps = expand(_config(products).products, "corrected", registry=REGISTRY).steps

    assert [step.produces for step in steps] == [("gauge_rain",), ("corrected",)]


def test_an_entry_reached_twice_contributes_its_steps_once():
    products = {
        "base": _entry(datasets=["radar"], steps=[_ratio(20)]),
        "once": _entry(
            input="base",
            steps=[_merge("base")],
        ),
    }

    expansion = expand(_config(products).products, "once", registry=REGISTRY)

    assert expansion.datasets == ("radar",)
    assert [step.produces for step in expansion.steps] == [("base",), ("once",)]


def test_datasets_come_in_order_without_repeats():
    products = {
        "first": _entry(datasets=["radar"], steps=[]),
        "second": _entry(datasets=["gauges"], steps=[]),
        "third": _entry(datasets=["radar"], steps=[]),
        "top": _entry(input="first", steps=[_merge("second"), _merge("third")]),
    }

    datasets, steps = expand(_config(products).products, "top", registry=REGISTRY)

    assert datasets == ("radar", "gauges")
    assert len(steps) == 2


def test_two_entries_that_name_each_other_are_refused():
    products = {
        "left": _entry(input="right"),
        "right": _entry(input="left"),
    }

    with pytest.raises(ValidationError) as caught:
        _config(products)

    message = str(caught.value)
    assert "left" in message
    assert "right" in message
    assert "reaches itself" in message
