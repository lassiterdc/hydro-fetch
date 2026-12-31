"""Review tests of the choice checks: an entry reached by name is followed like one written inline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hydro_fetch.product.options import load_registry
from hydro_fetch.query.config import FetchConfig

REGISTRY = load_registry(Path(__file__).with_name("steps_registry.yaml"))


def _entry(datasets: list[str], *steps: dict[str, Any]) -> dict[str, Any]:
    return {
        "quantity": "rain",
        "datasets": datasets,
        "class": "rainfall",
        "timestep": "P1D",
        "steps": list(steps),
    }


def _refused_places(products: dict[str, Any]) -> list[tuple[Any, ...]]:
    data = {"extent": "full_domain", "products": products, "raw_store": None, "retain_raw": False}
    try:
        FetchConfig.model_validate(data, context=REGISTRY)
    except ValidationError as error:
        return [tuple(item["loc"]) for item in error.errors()]
    return []


# A rate and an amount: no step can take both in one role.
MIXED = ["radar", "totals"]
MAX = {"decision": "reducer", "option": "max"}


def test_datasets_of_different_kinds_are_refused_at_a_step_of_their_own_entry():
    assert _refused_places({"daily": _entry(MIXED, MAX)}) == [("products", "daily", "steps", 0)]


@pytest.mark.parametrize(
    "consumer",
    [
        {"quantity": "rain", "input": "mixed", "class": "rainfall", "timestep": "P1D", "steps": [MAX]},
        _entry(["totals"], {"decision": "correction", "option": "difference", "inputs": {"reference": "mixed"}}),
    ],
    ids=["entry-input", "step-input"],
)
def test_datasets_of_different_kinds_are_refused_at_a_step_that_reads_them_by_name(consumer):
    places = _refused_places({"mixed": _entry(MIXED), "daily": consumer})

    assert places == [("products", "daily", "steps", 0)]
