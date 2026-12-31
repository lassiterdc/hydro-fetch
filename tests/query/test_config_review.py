"""Review tests of the fetch.yaml model: places of refusals, and agreement with the schema."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from hydro_fetch.product.options import load_registry
from hydro_fetch.query.config import FetchConfig, schema_bytes

REGISTRY = load_registry(Path(__file__).with_name("registry.yaml"))
VALIDATOR = jsonschema.Draft202012Validator(json.loads(schema_bytes()))


def _project(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "location": {"points": "gages.geojson", "buffer": {"distance": 5, "unit": "km"}},
        "products": {
            "rain": {
                "quantity": "rain",
                "datasets": ["radar"],
                "class": "rainfall",
                "timestep": "PT1H",
                "steps": [],
            }
        },
        "raw_store": None,
        "retain_raw": False,
    }
    data.update(overrides)
    return data


def _comparison(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": "study",
        "baseline": "rain",
        "variants": ["rain"],
        "periods": {"first": "2024-06-01", "last": "2024-06-30"},
        "measures": [{"measure": "bias", "settings": {}}],
        "matching": {"method": "nearest", "reducer": "mean", "smallest_share": 0.5},
    }
    item.update(overrides)
    return item


# One fault gives one refusal, at a place that is made of keys and positions of the file.


@pytest.mark.parametrize(
    ("overrides", "place"),
    [
        (
            {"location": {"points": "g.geojson", "buffer": {"distance": 5, "unit": "miles"}}},
            ("location", "buffer", "unit"),
        ),
        (
            {"comparisons": [_comparison(periods={"first": "2024-06-01", "last": "soon"})]},
            ("comparisons", 0, "periods", "last"),
        ),
        (
            {"comparisons": [_comparison(periods=[{"first": "2024-06-01", "last": "soon"}])]},
            ("comparisons", 0, "periods", 0, "last"),
        ),
        (
            {"comparisons": [_comparison(baseline={"store": "other"})], "stores_file": "stores.yaml"},
            ("comparisons", 0, "baseline", "product"),
        ),
    ],
    ids=["location", "one-period", "period-list", "store-product"],
)
def test_one_fault_in_a_field_with_two_forms_is_one_refusal_at_its_place(overrides, place):
    with pytest.raises(ValidationError) as caught:
        FetchConfig.model_validate(_project(**overrides), context=REGISTRY)

    assert [tuple(item["loc"]) for item in caught.value.errors()] == [place]


# The schema and the model without a registry agree on every spelling of no datum.


@pytest.mark.parametrize("datum", [" none ", "NONE ", " unknown", "null\t", "none", "  "])
def test_the_schema_and_the_model_agree_on_a_padded_word_for_no_datum(datum):
    data = _project()
    data["products"]["rain"]["datum"] = datum
    try:
        FetchConfig.model_validate(data)
        accepted = True
    except ValidationError:
        accepted = False

    assert VALIDATOR.is_valid(data) == accepted
