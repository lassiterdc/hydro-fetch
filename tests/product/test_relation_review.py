"""Review tests: which sources the reference comparison accepts for a stored product."""

from __future__ import annotations

from dataclasses import replace

from hydro_fetch.product.identity import Identity, Parent, derive
from hydro_fetch.product.options import resolve
from hydro_fetch.product.relation import StoreRecord
from tests.product.test_relation import RAIN, Request, _satisfies, registry  # noqa: F401

JANUARY = ["2020-01-01T00:00:00Z", "2020-02-01T00:00:00Z"]
FEBRUARY = ["2020-02-01T00:00:00Z", "2020-03-01T00:00:00Z"]
BOTH = {"valid_time": [JANUARY[0], FEBRUARY[1]]}


def test_refuses_a_span_partly_made_from_another_version(registry):  # noqa: F811
    parents = [
        Parent(Identity.from_source(source, ["rain"]), {"valid_time": span})
        for source, span in [(RAIN, JANUARY), (replace(RAIN, version="2"), FEBRUARY)]
    ]
    identity = derive(parents, variables=["rain"], extent=BOTH)
    stored = StoreRecord("a.nc", "grid", ("rain",), BOTH, identity)

    assert not _satisfies(stored, Request("grid", ("rain",), BOTH, (RAIN,), ()), registry)


def test_serves_variables_that_come_from_different_sources(registry):  # noqa: F811
    tide = replace(RAIN, dataset="tide_gauges")
    parents = [Parent(Identity.from_source(source, [name]), BOTH) for source, name in [(RAIN, "rain"), (tide, "level")]]
    identity = derive(parents, variables=["rain", "level"], extent=BOTH)
    stored = StoreRecord("a.nc", "grid", ("rain", "level"), BOTH, identity)

    assert _satisfies(stored, Request("grid", ("rain", "level"), BOTH, (RAIN, tide), ()), registry)


def test_a_window_dependent_sibling_variable_does_not_pin_the_raw_span(registry):  # noqa: F811
    step = replace(resolve("estimator", "quantile", registry=registry), produces=("corrected",))
    identity = derive(
        [Parent(Identity.from_source(RAIN, ["raw"]), BOTH)], [step], variables=["raw", "corrected"], extent=BOTH
    )
    stored = StoreRecord("a.nc", "grid", ("raw", "corrected"), BOTH, identity)

    assert _satisfies(stored, Request("grid", ("raw",), {"valid_time": JANUARY}, (RAIN,), ()), registry)
