"""Tests of the one canonical JSON serializer and the promotion marker."""

from __future__ import annotations

import pytest

from hydro_fetch.markers import promotable, promoted_module
from hydro_fetch.product.canonical import CanonicalJSONError, canonical_bytes, canonical_json


def test_equal_data_in_any_key_order_gives_identical_bytes():
    first = {"b": 1, "a": {"y": [1, 2], "x": None}}
    second = {"a": {"x": None, "y": [1, 2]}, "b": 1}
    assert canonical_bytes(first) == canonical_bytes(second)
    assert canonical_json(first) == '{"a":{"x":null,"y":[1,2]},"b":1}'
    assert canonical_bytes(first).decode("utf-8") == canonical_json(first)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_refuses_a_nan_and_an_infinity(bad):
    with pytest.raises(CanonicalJSONError):
        canonical_json({"value": bad})
    with pytest.raises(ValueError):
        canonical_bytes([bad])


def test_refuses_a_nested_non_finite_number():
    with pytest.raises(CanonicalJSONError):
        canonical_json({"a": [1, {"b": [float("nan")]}]})


def test_serializer_carries_the_promotion_marker():
    assert promoted_module(canonical_json) == "shared.canonical_json"
    assert promoted_module(canonical_bytes) == "shared.canonical_json"


def test_promotable_records_the_module_and_changes_nothing_else():
    def add(a, b):
        return a + b

    marked = promotable("shared.example")(add)
    assert marked is add
    assert promoted_module(marked) == "shared.example"
    assert marked(2, 3) == 5
    assert promoted_module(add) == "shared.example"
    assert promotable("  shared.trimmed  ")(add) is add
    assert promoted_module(add) == "shared.trimmed"
    with pytest.raises(ValueError):
        promotable("")
