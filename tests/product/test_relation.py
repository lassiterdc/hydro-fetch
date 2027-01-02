"""Tests of the relation declaration, using a reference comparison that reads only declared values."""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from hydro_fetch.product.identity import Identity, Parent, SourceEntry, derive, history
from hydro_fetch.product.options import OptionRefused, load_registry, resolve
from hydro_fetch.product.profile import extent_contains
from hydro_fetch.product.relation import StoreRecord, declare_relation, describe_store

REGISTRY = """
decisions:
  estimator:
    text: an entry of a test
    owner: correction
    policy: selection_required
    options:
      ratio:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: json:dumps
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
        settings:
          upper:
            text: an entry of a test
            type: float
            contested: {range: [10, 100]}
          threads:
            text: an entry of a test
            type: int
            default: 1
            ground: it does not change a value
            relation: not_compared
      quantile:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: json:dumps
        window_dependence: {temporal: dependent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
      additive:
        text: an entry of a test
        state: enabled_future
  reducer:
    text: an entry of a test
    owner: resampling
    policy: selection_required
    options:
      mean:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: json:dumps
        window_dependence: {temporal: independent, spatial: dependent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: rate, time: period}
datasets: {}
shared:
  value_version: "1"
  libraries:
    numpy: ["2.0"]
    xarray: ["2026.9.0"]
    zarr: ["3.1.6"]
    netcdf4: ["1.7.6"]
    shapely: ["2.2.0"]
    rioxarray: ["0.19.0"]
    rasterio: ["0.19.0"]
    pandas: ["3.1.2"]
    pint: ["0.25.3"]
    geopandas: ["1.2.1"]
    eccodes: ["2.51.0"]
    eccodeslib: ["2.50.2.38"]
    pyproj: ["3.8.0"]
units:
  rate: mm/h
  amount: mm
  level: m
"""

EXTENT = {
    "valid_time": ["2020-01-01T00:00:00Z", "2020-01-31T00:00:00Z"],
    "realization": ["m1", "m2", "m3"],
}
SHORTER = {"valid_time": ["2020-01-05T00:00:00Z", "2020-01-10T00:00:00Z"]}
RAIN = SourceEntry("gauges", "1", "observed")


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    return load_registry(path)


@dataclass(frozen=True)
class Request:
    product_class: str
    variables: tuple[str, ...]
    extent: dict
    sources: tuple[SourceEntry, ...]
    steps: tuple


def _stored(step) -> StoreRecord:
    variables = ("rain", "snow")
    identity = derive(
        [Parent(Identity.from_source(RAIN, variables), EXTENT)],
        [replace(step, produces=variables)],
        variables=variables,
        extent=EXTENT,
    )
    return StoreRecord("a.nc", "grid", variables, EXTENT, identity)


def _satisfies(stored: StoreRecord, request: Request, registry) -> bool:
    """The reference comparison: every rule it applies is read from the declaration."""
    found = [history(stored.identity, variable, request.extent) for variable in request.variables]
    if not all(part.covered for part in found):
        return False
    used = {entry.key for part in found for entry in (*part.sources, *part.steps)}
    steps = [step for step in stored.identity.steps if step.key in used]
    declared = declare_relation(steps, registry=registry)
    pair = (stored.product_class, request.product_class)
    if pair[0] != pair[1] and pair not in declared.class_exceptions:
        return False

    exact_axes = {
        axis
        for arm, value in declared.window_dependence.items()
        if value == "dependent"
        for axis in declared.arm_axes[arm]
    }
    for axis, wanted in request.extent.items():
        role, held = declared.axis_roles[axis], stored.extent[axis]
        relation = "exact" if axis in exact_axes else role.relation
        if relation == "exact" and wanted != held:
            return False
        if relation == "contains" and not extent_contains(role.extent_kind, held, wanted):
            return False

    # The whole store may hold more than the request; what made the requested data must match.
    assert declared.fields["source_list"] == "contains"
    if {entry.key for part in found for entry in part.sources} != {entry.key for entry in request.sources}:
        return False
    assert declared.fields["step_list"] == "exact"
    if len(steps) != len(request.steps):
        return False
    for held_step, wanted_step in zip(steps, request.steps, strict=True):
        if (held_step.decision, held_step.option) != (wanted_step.decision, wanted_step.option):
            return False
        for name, value in wanted_step.settings.items():
            relation = declared.settings[held_step.decision, held_step.option, name]
            if relation != "not_compared" and held_step.settings[name] != value:
                return False
    return True


@pytest.fixture
def ratio(registry):
    return resolve("estimator", "ratio", {"upper": 20}, registry=registry)


def _request(step, **changes) -> Request:
    return replace(Request("grid", ("rain", "snow"), dict(EXTENT), (RAIN,), (step,)), **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"variables": ("snow",)},
        {"extent": {**EXTENT, **SHORTER}},
        {"extent": {**EXTENT, "realization": ["m2"]}},
    ],
    ids=["same", "fewer_variables", "shorter_span", "fewer_members"],
)
def test_serves_what_the_store_contains(registry, ratio, changes):
    assert _satisfies(_stored(ratio), _request(ratio, **changes), registry)


def test_serves_a_different_not_compared_setting(registry, ratio):
    wanted = resolve("estimator", "ratio", {"upper": 20, "threads": 8}, registry=registry)
    assert _satisfies(_stored(ratio), _request(wanted), registry)


@pytest.mark.parametrize(
    ("option", "settings"),
    [("quantile", {}), ("ratio", {"upper": 50})],
    ids=["another_option", "another_setting"],
)
def test_refuses_another_method_choice(registry, ratio, option, settings):
    wanted = resolve("estimator", option, settings, registry=registry)
    assert not _satisfies(_stored(ratio), _request(wanted), registry)


@pytest.mark.parametrize(
    "changes",
    [
        {"sources": (replace(RAIN, version="2"),)},
        {"product_class": "time_series"},
        {"variables": ("hail",)},
        {"extent": {**EXTENT, "realization": ["m4"]}},
    ],
    ids=["another_version", "another_class", "missing_variable", "missing_member"],
)
def test_refuses_what_the_store_lacks(registry, ratio, changes):
    assert not _satisfies(_stored(ratio), _request(ratio, **changes), registry)


def test_window_dependent_product_refuses_another_span(registry):
    step = resolve("estimator", "quantile", registry=registry)
    stored = _stored(step)
    assert _satisfies(stored, _request(step), registry)
    assert not _satisfies(stored, _request(step, extent={**EXTENT, **SHORTER}), registry)
    assert _satisfies(stored, _request(step, extent={**EXTENT, "realization": ["m2"]}), registry)


def test_window_dependence_is_the_strongest_per_arm(registry, ratio):
    quantile = resolve("estimator", "quantile", registry=registry)
    mean = resolve("reducer", "mean", registry=registry)
    independent = {"temporal": "independent", "spatial": "independent"}
    assert declare_relation(registry=registry).window_dependence == independent
    assert declare_relation([ratio], registry=registry).window_dependence == independent
    for steps in ([quantile, mean, ratio], [ratio, mean, quantile]):
        declared = declare_relation(steps, registry=registry)
        assert declared.window_dependence == {"temporal": "dependent", "spatial": "dependent"}


def test_a_setting_without_a_stated_relation_is_exact(registry):
    assert declare_relation(registry=registry).settings == {
        ("estimator", "ratio", "upper"): "exact",
        ("estimator", "ratio", "threads"): "not_compared",
    }


@pytest.mark.parametrize(
    ("decision", "option"),
    [("estimator", "additive"), ("estimator", "missing"), ("unknown", "ratio")],
)
def test_step_without_a_supported_option_is_refused(registry, ratio, decision, option):
    with pytest.raises(OptionRefused):
        declare_relation([replace(ratio, decision=decision, option=option)], registry=registry)


def test_the_declaration_states_the_scopes_and_the_rule_of_a_listed_days_file(registry):
    declared = declare_relation(registry=registry)
    assert declared.fields["lost_days"] == "exact"
    assert declared.fields["value_versions"] == "exact"
    assert declared.fields["source_files"] == "contains"
    assert declared.fields["product_class"] == "not_compared"
    assert declared.fields["code_identity"] == "not_compared"
    assert declared.fields["config_identity"] == "not_compared"
    assert declared.scopes == {
        "lost_days": "requested_days",
        "value_versions": "used_options_and_shared",
        "source_files": "needed_files",
    }
    assert declared.lost_day_files == {"interval_start": None, "interval_end": -1, "instantaneous": None}


def test_store_description_is_not_authoritative_and_ignores_record_order(ratio):
    first = _stored(ratio)
    second = replace(first, path="b.nc")
    description = describe_store([second, first])
    assert description.authoritative is False
    assert description.records == (first, second)
    assert describe_store([first, second]) == description
