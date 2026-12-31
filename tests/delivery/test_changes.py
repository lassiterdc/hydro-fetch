"""Tests of the delivery changes: the registered options of T1 and `apply`."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery.changes import DeliveryError, apply, marks, spans
from hydro_fetch.product.options import OptionRefused

START = "2024-01-01T00:00"
FEATURES = ("A", "B")


def series(
    rows: Any,
    *,
    units: str = "m",
    start: str = START,
    features: tuple[str, ...] = FEATURES,
    name: str = "water",
) -> xr.Dataset:
    """Return a dataset with one variable over hourly UTC stamps and the given columns."""
    values = np.asarray(rows, dtype="float64")
    if values.ndim == 1:
        values = values[:, None]
    times = pd.date_range(start, periods=values.shape[0], freq="h").to_numpy()
    coords = {"time": times, "feature": list(features)[: values.shape[1]]}
    return xr.Dataset({name: (("time", "feature"), values, {"units": units})}, coords=coords)


def _times(periods: int) -> np.ndarray:
    return pd.date_range(START, periods=periods, freq="h").to_numpy()


def test_apply_returns_changed_data_and_the_step():
    data = series([[1.0, 2.0], [3.0, 4.0]])
    changed, step = apply(data, "delivery_units", "linear", {"target": "ft"})
    assert (step.decision, step.option) == ("delivery_units", "linear")
    assert step.settings["target"] == "ft"
    assert step.produces == ("water",)
    assert changed["water"].attrs["units"] == "ft"
    assert np.array_equal(changed["water"].values, data["water"].values / 0.3048)
    assert data["water"].attrs["units"] == "m"


@pytest.mark.parametrize(
    ("decision", "selection", "settings"),
    [
        ("delivery_units", "cubic", {"target": "m"}),
        ("delivery_units", "linear", None),
        ("delivery_units", "linear", {"target": "m", "extra": 1}),
        ("delivery_clock", "zone", {"clock": None}),
        ("delivery_unknown", "linear", None),
    ],
)
def test_bad_selection_or_settings_is_refused_by_the_registry(decision, selection, settings):
    with pytest.raises(OptionRefused):
        apply(series([[1.0]]), decision, selection, settings)


def test_interpolate_fills_an_interior_gap_and_names_the_time():
    data = series([[1.0, 10.0], [np.nan, 10.0], [3.0, 10.0]])
    changed, step = apply(data, "delivery_missing_inside", "interpolate")
    assert changed["water"].sel(feature="A").values.tolist() == [1.0, 2.0, 3.0]
    assert changed["water"].sel(feature="B").values.tolist() == [10.0, 10.0, 10.0]
    assert step.produces == ("water",)
    assert step.settings["times"] == {"water": {"A": [["2024-01-01T01:00:00Z", "2024-01-01T01:00:00Z"]]}}


def test_interpolate_reports_an_unbroken_stretch_as_one_pair():
    data = series([[1.0], [np.nan], [np.nan], [np.nan], [5.0]])
    changed, step = apply(data, "delivery_missing_inside", "interpolate")
    assert changed["water"].values[:, 0].tolist() == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert step.settings["times"]["water"]["A"] == [["2024-01-01T01:00:00Z", "2024-01-01T03:00:00Z"]]


def test_interpolate_leaves_the_ends_missing():
    data = series([[np.nan], [2.0], [4.0], [np.nan]])
    changed, step = apply(data, "delivery_missing_inside", "interpolate")
    assert np.array_equal(changed["water"].values, data["water"].values, equal_nan=True)
    assert step.settings["times"] == {}


@pytest.mark.parametrize(
    ("decision", "selection"),
    [("delivery_missing_inside", "interpolate"), ("delivery_missing_ends", "hold")],
)
def test_all_missing_series_stays_missing(decision, selection):
    data = series([[np.nan], [np.nan], [np.nan]])
    changed, step = apply(data, decision, selection)
    assert np.isnan(changed["water"].values).all()
    assert step.settings["times"] == {}


def test_hold_holds_both_ends_and_leaves_inside_gaps():
    data = series([[np.nan], [2.0], [np.nan], [6.0], [np.nan]])
    changed, step = apply(data, "delivery_missing_ends", "hold")
    np.testing.assert_equal(changed["water"].values[:, 0], [2.0, 2.0, np.nan, 6.0, 6.0])
    assert step.settings["times"] == {
        "water": {
            "A": [
                ["2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z"],
                ["2024-01-01T04:00:00Z", "2024-01-01T04:00:00Z"],
            ]
        }
    }


def _with_ends_and_inside_gap() -> xr.Dataset:
    return series(
        [
            [np.nan, 7.0],
            [1.0, 7.0],
            [np.nan, 7.0],
            [np.nan, 7.0],
            [4.0, 7.0],
            [np.nan, 7.0],
        ]
    )


def test_dry_inside_writes_zero_only_between_the_readings():
    changed, step = apply(_with_ends_and_inside_gap(), "delivery_missing_inside", "dry")
    np.testing.assert_equal(changed["water"].values[:, 0], [np.nan, 1.0, 0.0, 0.0, 4.0, np.nan])
    assert step.settings["times"] == {"water": {"A": [["2024-01-01T02:00:00Z", "2024-01-01T03:00:00Z"]]}}
    np.testing.assert_array_equal(changed["water"].values[:, 1], [7.0] * 6)


def test_dry_ends_writes_zero_only_at_the_ends():
    changed, step = apply(_with_ends_and_inside_gap(), "delivery_missing_ends", "dry")
    np.testing.assert_equal(changed["water"].values[:, 0], [0.0, 1.0, np.nan, np.nan, 4.0, 0.0])
    assert step.settings["times"] == {
        "water": {
            "A": [
                ["2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z"],
                ["2024-01-01T05:00:00Z", "2024-01-01T05:00:00Z"],
            ]
        }
    }


def test_complete_series_records_no_treatment_times():
    data = series([[1.0], [2.0], [3.0]])
    for decision, selection in (
        ("delivery_missing_inside", "interpolate"),
        ("delivery_missing_inside", "dry"),
        ("delivery_missing_ends", "hold"),
        ("delivery_missing_ends", "dry"),
    ):
        _, step = apply(data, decision, selection)
        assert step.settings["times"] == {}


def test_linear_divides_millimetres_by_25_4_to_inches():
    values = np.array([[25.4, 1.0], [0.0, 123.456]])
    data = series(values, units="mm")
    changed, step = apply(data, "delivery_units", "linear", {"target": "inch"})
    assert np.array_equal(changed["water"].values, values / 25.4)
    assert step.settings["factors"] == {"water": {"from": "mm", "divide_by": 25.4}}
    assert changed["water"].attrs["units"] == "inch"


def test_linear_divides_metres_by_0_3048_to_feet():
    values = np.array([[1.0, 2.5], [3.0, 4.0]])
    data = series(values, units="m")
    changed, step = apply(data, "delivery_units", "linear", {"target": "ft"})
    assert np.array_equal(changed["water"].values, values / 0.3048)
    assert step.settings["factors"] == {"water": {"from": "m", "divide_by": 0.3048}}


def test_linear_records_factor_one_when_no_change():
    data = series([[1.5, 2.5]], units="m")
    changed, step = apply(data, "delivery_units", "linear", {"target": "m"})
    assert np.array_equal(changed["water"].values, data["water"].values)
    assert step.settings["factors"] == {"water": {"from": "m", "multiply_by": 1.0}}


@pytest.mark.parametrize(
    ("units", "target"),
    [
        ("m", "mm/hour"),
        ("degC", "degF"),
        ("degC", "degC"),
        ("degC", "K"),
        ("m", "degC"),
        ("m", "not_a_unit"),
        ("not_a_unit", "m"),
    ],
)
def test_linear_refuses_incompatible_and_offset_units(units, target):
    data = series([[1.0, 2.0]], units=units)
    with pytest.raises(DeliveryError):
        apply(data, "delivery_units", "linear", {"target": target})


def test_linear_refuses_a_variable_without_a_unit():
    data = series([[1.0, 2.0]])
    del data["water"].attrs["units"]
    with pytest.raises(DeliveryError):
        apply(data, "delivery_units", "linear", {"target": "m"})


def test_clock_records_requested_clock_and_every_offset():
    times = pd.to_datetime(["2024-01-15T12:00", "2024-07-15T12:00"]).to_numpy()
    data = series([[1.0], [2.0]]).assign_coords(time=times)
    changed, step = apply(data, "delivery_clock", "zone", {"clock": "America/New_York"})
    assert step.settings["clock"] == "America/New_York"
    assert step.settings["utc_offsets"] == ["-04:00", "-05:00"]
    assert np.array_equal(changed["water"].values, data["water"].values)


@pytest.mark.parametrize(
    ("clock", "offsets"),
    [("UTC", ["+00:00"]), ("-05:00", ["-05:00"])],
)
def test_clock_records_a_fixed_clock(clock, offsets):
    data = series([[1.0], [2.0]])
    _, step = apply(data, "delivery_clock", "zone", {"clock": clock})
    assert step.settings["utc_offsets"] == offsets


def test_clock_refuses_an_unknown_clock():
    with pytest.raises(DeliveryError):
        apply(series([[1.0]]), "delivery_clock", "zone", {"clock": "Mars/Olympus"})


def test_spans_groups_unbroken_true_stretches():
    times = pd.date_range(START, periods=5, freq="h")
    assert spans(np.array([True, True, False, True, False]), times) == [
        ["2024-01-01T00:00:00Z", "2024-01-01T01:00:00Z"],
        ["2024-01-01T03:00:00Z", "2024-01-01T03:00:00Z"],
    ]


def test_marks_returns_the_coordinates_that_are_no_dimension():
    data = series([[1.0, 2.0]]).assign_coords(longitude=("feature", [10.0, 20.0]), latitude=("feature", [30.0, 40.0]))
    assert marks(data) == ["latitude", "longitude"]


def test_shorten_keeps_shared_prefixes_and_text_columns_apart():
    data = xr.Dataset(
        {
            "water_surface_elevation": (
                ("time", "feature"),
                [[1.0, 2.0], [3.0, 4.0]],
                {"units": "m"},
            ),
            "water_surface_velocity": (
                ("time", "feature"),
                [[0.1, 0.2], [0.3, 0.4]],
                {"units": "m/s"},
            ),
        },
        coords={"time": _times(2), "feature": ["A", "B"]},
    )
    changed, step = apply(data, "delivery_names", "shorten")
    columns = step.settings["columns"]
    bases = [str(name) for name in changed.data_vars]
    text = [base + "_t" for base in bases]
    assert len(set(bases)) == 2
    assert len({name.casefold() for name in bases}) == 2
    all_columns = bases + text
    assert len({name.casefold() for name in all_columns}) == len(all_columns)
    assert all(len(name.encode("utf-8")) <= 10 for name in all_columns)
    assert set(columns) == set(bases)
    assert set(columns.values()) == set(map(str, data.data_vars))
    assert set(map(str, data.data_vars)) != set(bases)
    assert step.settings["length"] == 10
    assert step.settings["suffix"] == "_t"


def test_shorten_counts_case_text_columns_and_reserved_names():
    coords = {
        "time": _times(1),
        "feature": ["A"],
        "abcdefgh_t": ("feature", [1.0]),
        "feature_id": ("feature", ["A"]),
    }
    data = xr.Dataset(
        {
            "abcdefgh": (("time", "feature"), [[1.0]]),
            "RainfallRate": (("time", "feature"), [[2.0]]),
            "rainfallrate": (("time", "feature"), [[3.0]]),
        },
        coords=coords,
    )
    changed, step = apply(data, "delivery_names", "shorten")
    columns = step.settings["columns"]
    bases = [str(name) for name in changed.data_vars]
    marks_now = marks(changed)
    assert len(set(bases)) == 3
    assert len({name.casefold() for name in bases}) == 3
    assert "feature_id" not in changed.coords
    assert "abcdefgh_t" not in changed.coords
    assert all(len(name.encode("utf-8")) <= 10 for name in [*bases, *marks_now])
    assert all(len((name + "_t").encode("utf-8")) <= 10 for name in bases)
    all_columns = [*bases, *[name + "_t" for name in bases], *marks_now]
    assert len({name.casefold() for name in all_columns}) == len(all_columns)
    assert not {"time", "feature_id"}.intersection(name.casefold() for name in all_columns)
    assert "abcdefgh" in columns
    assert set(columns.values()) == {"abcdefgh", "RainfallRate", "rainfallrate", "abcdefgh_t", "feature_id"}


def test_shorten_keeps_a_variable_off_the_reserved_time_column():
    data = series([[1.0]], name="time_series")
    changed, step = apply(data, "delivery_names", "shorten", {"length": 6})
    (short,) = map(str, changed.data_vars)
    assert short != "time"
    assert len(short.encode("utf-8")) <= 4
    assert step.settings["columns"] == {short: "time_series"}


def test_shorten_never_splits_a_character():
    data = xr.Dataset(
        {"🌊🌊🌊": (("time", "feature"), [[1.0]])},
        coords={"time": _times(1), "feature": ["A"]},
    )
    changed, _ = apply(data, "delivery_names", "shorten")
    (short,) = map(str, changed.data_vars)
    assert short == "🌊🌊"
    assert len((short + "_t").encode("utf-8")) == 10


def test_shorten_uses_the_requested_length_and_suffix():
    data = series([[1.0]], name="rainfall")
    changed, step = apply(data, "delivery_names", "shorten", {"length": 6, "suffix": "_x"})
    (short,) = map(str, changed.data_vars)
    assert short == "rain"
    assert len((short + "_x").encode("utf-8")) <= 6
    assert step.settings["columns"] == {"rain": "rainfall"}
    assert step.settings["length"] == 6
    assert step.settings["suffix"] == "_x"
