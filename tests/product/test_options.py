import json
import warnings
from datetime import date

import pytest

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import (
    KnownIssueWarning,
    OptionRefused,
    Quantity,
    RegistryError,
    implementation,
    known_issue_report,
    load_registry,
    resolve,
    resolve_source,
)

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
          input: {cells: 0, days_before: 1, days_after: 1}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
        known_issues: [unstable near zero]
        settings:
          upper:
            text: an entry of a test
            type: float
            contested: {range: [10, 100]}
          count:
            text: an entry of a test
            type: int
            default: 1
            ground: one value is enough
      quantile:
        text: an entry of a test
        state: enabled_future
  fill:
    text: an entry of a test
    owner: resampling
    policy: named_default
    default: missing
    ground: it is the only option that is not wrong
    options:
      missing:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: json:loads
        window_dependence: {temporal: independent, spatial: independent}
        datum_from: input
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: none
        kinds:
          - accepts: {input: {kind: level, time: instant}}
            gives: {kind: level, time: instant}
      zero:
        text: an entry of a test
        state: ruled_out
        reason: missing would read as zero
datasets:
  gauges:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: amount, time: period, closing_file: next_day}
      stage: {kind: level, time: instant}
    classes: [time_series]
    axes: [valid_time, horizontal]
    arose: observed
    version: "1"
    first_day: "2024-01-01"
    grid: none
    full_domain:
      crs: EPSG:4326
      geometry: {type: Polygon, coordinates: [[[-85, 30], [-84, 30], [-84, 31], [-85, 31], [-85, 30]]]}
  radar:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: rate, time: period, closing_file: same_day}
    classes: [grid]
    axes: [valid_time, horizontal]
    arose: observed
    version: "12"
    first_day: 2014-01-01
    grid: {crs: EPSG:4326, x: [-130, -60], y: [20, 55], nx: 8401, ny: 4201}
  model:
    text: an entry of a test
    state: enabled_future
    quantities: {rain: }
    classes: [grid]
    axes: [valid_time, horizontal]
    arose: forecast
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


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    return load_registry(path)


@pytest.mark.parametrize(
    ("decision", "selection", "settings", "value"),
    [
        ("unheard_of", "ratio", {}, "ratio"),
        ("estimator", None, {"upper": 20}, None),
        ("estimator", "median", {}, "median"),
        ("estimator", "quantile", {}, "quantile"),
        ("fill", "zero", None, "zero"),
        ("estimator", "ratio", {"upper": 20, "lower": 3}, 3),
        ("estimator", "ratio", {}, {}),
        ("estimator", "ratio", {"upper": "20"}, "20"),
        ("estimator", "ratio", {"upper": True}, True),
        ("estimator", "ratio", {"upper": float("inf")}, float("inf")),
        ("estimator", "ratio", {"upper": 20, "count": 1.5}, 1.5),
    ],
)
def test_refusal_names_the_decision_and_the_value_received(registry, decision, selection, settings, value):
    with pytest.raises(OptionRefused) as refused:
        resolve(decision, selection, settings, registry=registry)
    assert (refused.value.decision, refused.value.value) == (decision, value)
    assert decision in str(refused.value)
    assert repr(value) in str(refused.value)


@pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")
def test_equal_numbers_of_different_types_give_one_key(registry):
    first = resolve("estimator", "ratio", {"upper": 1, "count": 2}, registry=registry)
    second = resolve("estimator", "ratio", {"upper": 1.0, "count": 2.0}, registry=registry)
    assert first.key == second.key
    assert json.dumps(first.settings, sort_keys=True) == '{"count": 2, "upper": 1.0}'


def test_named_default_applies_when_nothing_is_selected(registry):
    assert resolve("fill", registry=registry).option == "missing"


def test_a_known_issue_warns_on_every_resolve_and_is_reported(registry):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("default")
        warnings.simplefilter("always", KnownIssueWarning)
        steps = [resolve("estimator", "ratio", {"upper": 20}, registry=registry) for _ in range(2)]
    assert steps[0].settings == {"upper": 20.0, "count": 1}
    assert [str(item.message) for item in caught] == ["estimator=ratio: unstable near zero"] * 2
    assert known_issue_report(registry=registry) == "estimator=ratio: unstable near zero"


def test_implementation_imports_the_named_function(registry):
    assert implementation(resolve("fill", registry=registry), registry=registry) is json.loads


def test_resolve_source_returns_the_named_datasets(registry):
    assert resolve_source("rain", ["radar", "gauges"], registry=registry) == ("radar", "gauges")


@pytest.mark.parametrize(
    ("quantity", "datasets", "value"),
    [
        ("wind", ["radar"], ["radar"]),
        ("rain", [], []),
        ("rain", None, None),
        ("rain", "radar", "radar"),
        ("rain", ["radar", "satellite"], "satellite"),
        ("rain", ["model"], "model"),
        ("stage", ["radar"], "radar"),
    ],
)
def test_source_refusals(registry, quantity, datasets, value):
    with pytest.raises(OptionRefused) as refused:
        resolve_source(quantity, datasets, registry=registry)
    assert (refused.value.decision, refused.value.value) == (quantity, value)


def test_shipped_registry_loads_with_the_delivery_and_resampling_decisions():
    shipped = load_registry()
    assert set(shipped.decisions) == {
        "duplicate_records",
        "cell_to_feature",
        "delivery_form",
        "delivery_missing_inside",
        "delivery_missing_ends",
        "delivery_units",
        "delivery_clock",
        "delivery_stamps",
        "delivery_names",
        "instant_rate_period",
        "temporal_reducer",
        "time_axis",
        "spatial_method",
    }
    grid = Grid("EPSG:4326", (-130, -60), (20, 55), 7000, 3500)
    api = "CO-OPS data API"

    def level(name):
        return {name: Quantity("level", "instant")}

    assert {
        name: (item.state, dict(item.quantities), item.version, item.first_day, item.grid)
        for name, item in shipped.datasets.items()
    } == {
        "mrms_v12": ("supported", {"rainfall_rate": Quantity("rate", "instant")}, "12", date(2020, 10, 15), grid),
        "mrms_pass2_1hr": (
            "supported",
            {"rainfall": Quantity("amount", "period", "next_day")},
            "12",
            date(2020, 10, 15),
            grid,
        ),
        "aorc": (
            "supported",
            {"rainfall": Quantity("amount", "period", "next_day")},
            "1.1",
            date(1979, 2, 1),
            Grid("EPSG:4326", (-130 - 1 / 240, -60 + 1 / 240), (20 - 1 / 240, 55 + 1 / 240), 8401, 4201),
        ),
        "mrms_v11": ("enabled_future", {"rainfall_rate": Quantity()}, "11", None, None),
        "mrms_reanalysis": (
            "supported",
            {"rainfall_rate": Quantity("rate", "instant")},
            "1.0",
            date(2001, 1, 1),
            grid,
        ),
        "tide_gage_level_6min": ("supported", level("water_surface_elevation"), api, date(1990, 1, 1), None),
        "tide_gage_level_1hr": ("supported", level("water_surface_elevation"), api, date(1854, 1, 1), None),
        "tide_gage_prediction_6min": ("supported", level("astronomical_tide"), api, date(1854, 1, 1), None),
        "tide_gage_high_low": ("enabled_future", {"water_surface_elevation": Quantity()}, None, None, None),
    }
    assert shipped.units == {"rate": "mm/h", "amount": "mm", "level": "m"}
    assert shipped.shared.value_version == "1"


@pytest.mark.parametrize(
    ("old", "new", "entry"),
    [
        ("contested: {range: [10, 100]}", "contested: {range: [100, 10]}", "settings.upper"),
        ("    policy: selection_required\n", "    policy: selection_required\n    default: ratio\n", "estimator"),
        ("default: missing", "default: zero", "fill"),
        ("implementation: json:dumps", "implementation: json.dumps", "options.ratio"),
    ],
)
def test_a_contradictory_entry_is_refused_at_load(tmp_path, old, new, entry):
    path = tmp_path / "options.yaml"
    path.write_text(REGISTRY.replace(old, new), encoding="utf-8")
    with pytest.raises(RegistryError, match=entry):
        load_registry(path)


def test_a_supported_dataset_gives_the_facts_of_each_quantity(registry):
    assert dict(registry.datasets["gauges"].quantities) == {
        "rain": Quantity("amount", "period", "next_day"),
        "stage": Quantity("level", "instant"),
    }


def test_a_dataset_that_is_not_supported_loads_without_the_facts(registry):
    assert dict(registry.datasets["model"].quantities) == {"rain": Quantity()}


@pytest.mark.parametrize(
    "quantities",
    [
        "{x: {kind: level}}",
        "{x: {time: instant}}",
        "{x: {kind: depth, time: instant}}",
        "{x: {kind: level, time: hourly}}",
        "{x: {kind: rate, time: period, closing_file: later}}",
        "{x: {kind: amount, time: instant}}",
        "{x: {kind: rate, time: period}}",
        "{x: {kind: level, time: instant, closing_file: same_day}}",
    ],
    ids=[
        "missing-time",
        "missing-kind",
        "unknown-kind",
        "unknown-time",
        "unknown-closing-file",
        "amount-at-instant",
        "period-without-closing-file",
        "instant-with-closing-file",
    ],
)
def test_a_supported_quantity_with_bad_facts_is_refused_with_its_entry(tmp_path, quantities):
    path = tmp_path / "options.yaml"
    path.write_text(
        "decisions: {}\ndatasets:\n"
        f"  z: {{text: an entry of a test, state: supported, quantities: {quantities}, classes: [grid], axes: [valid_time], arose: observed,\n"
        '      version: "1", first_day: "2024-01-01", grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 1, ny: 1}}\n'
        "shared: {value_version: '1', libraries: {numpy: ['2.0'], xarray: ['2026.9.0'], zarr: ['3.1.6'],\n"
        "  netcdf4: ['1.7.6'], shapely: ['2.2.0'], rioxarray: ['0.19.0'], rasterio: ['1.4.4'], pandas: ['3.1.2'], pint: ['0.25.3'],\n"
        "  geopandas: ['1.2.1'], eccodes: ['2.51.0'], eccodeslib: ['2.50.2.38'], pyproj: ['3.8.0']}}\n"
        "units: {rate: mm/h, amount: mm, level: m}\n",
        encoding="utf-8",
    )
    with pytest.raises(RegistryError) as refused:
        load_registry(path)
    assert "datasets.z.quantities.x" in str(refused.value)
