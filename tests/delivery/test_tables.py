"""Tests of the CSV and JSON table forms: the row table, both writers and both readers."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery import DeliveryError, tables
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

from . import products

FORMATS = ["csv", "json"]
TIMES = pd.date_range("2024-01-01 00:00", periods=3, freq="h")
FEATURES = ("A", "0012")
WATER = np.array([[0.0, 1 / 3], [np.nan, -0.30000000000000004], [2.5, 0.0]])


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def request(**overrides):
    out = {"units": "m", "clock": "UTC"}
    out.update(overrides)
    return out


def marks():
    return {
        "preliminary": (("time", "feature"), np.array([[True, False], [False, True], [True, False]])),
        "flags": (("time", "feature"), np.array([["0,1", ""], ["x", "y"], ["", "z"]], dtype=object)),
        "zone_flag": (("time", "feature"), np.array([[0, 1], [1, 0], [0, 0]], dtype="int8")),
        "longitude": ("feature", np.array([-76.33, -76.34])),
    }


def reader(form):
    return tables.read_csv if form == "csv" else tables.read_json


def root(target):
    text = Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    return next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)


@pytest.mark.parametrize("form", FORMATS)
def test_both_forms_write_and_read_the_table(tmp_path, form):
    source = products.source(
        tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES, times=TIMES, marks=marks()
    )
    target = tmp_path / f"out.{form}"
    result = deliver(source, form, target, request(), run_context=products.RUN)
    assert result == target
    back = reader(form)(result)

    assert list(back.data_vars) == ["water"]
    assert {"preliminary", "flags", "zone_flag", "longitude"} <= set(map(str, back.coords))
    assert list(back["feature"].values) == list(FEATURES)
    assert list(back.indexes["time"]) == list(TIMES)
    values = back["water"].transpose("time", "feature").values
    assert np.array_equal(values, WATER, equal_nan=True)
    assert values[0, 0] == 0.0 and np.isnan(values[1, 0]) and values[2, 1] == 0.0
    assert back["flags"].transpose("time", "feature").values.tolist() == [
        ["0,1", ""],
        ["x", "y"],
        ["", "z"],
    ]
    preliminary = back["preliminary"].transpose("time", "feature").values
    zone_flag = back["zone_flag"].transpose("time", "feature").values
    longitude = back["longitude"].values
    if form == "json":
        assert preliminary.dtype == bool
        assert preliminary.tolist() == [[True, False], [False, True], [True, False]]
        assert zone_flag.dtype.kind in "iu"
        assert zone_flag.tolist() == [[0, 1], [1, 0], [0, 0]]
        assert longitude.dtype.kind == "f"
        assert longitude.tolist() == [[-76.33, -76.34]] * 3
    else:
        assert preliminary.dtype != bool
        assert preliminary.tolist() == [["True", "False"], ["False", "True"], ["True", "False"]]
        assert zone_flag.tolist() == [["0", "1"], ["1", "0"], ["0", "0"]]
        assert longitude.tolist() == [["-76.33", "-76.34"]] * 3


@pytest.mark.parametrize("form", FORMATS)
def test_each_time_carries_its_offset_over_a_summer_time_change(tmp_path, form):
    times = pd.to_datetime(["2024-03-10 05:00", "2024-03-10 06:00", "2024-03-10 07:00", "2024-03-10 08:00"])
    source = products.source(tmp_path / "source.nc", rows={"water": [[1.0], [2.0], [3.0], [4.0]]}, times=times)
    target = tmp_path / f"out.{form}"
    deliver(source, form, target, request(clock="America/New_York"), run_context=products.RUN)

    text = target.read_text(encoding="utf-8")
    if form == "csv":
        lines = text.splitlines()
        column = lines[0].split(",").index("time")
        stamps = [line.split(",")[column] for line in lines[1:]]
    else:
        stamps = [record["time"] for record in json.loads(text)]
    assert stamps == [
        "2024-03-10T00:00:00-05:00",
        "2024-03-10T01:00:00-05:00",
        "2024-03-10T03:00:00-04:00",
        "2024-03-10T04:00:00-04:00",
    ]
    back = reader(form)(target)
    assert list(back.indexes["time"]) == list(times)
    assert back["water"].values[:, 0].tolist() == [1.0, 2.0, 3.0, 4.0]
    assert json.loads(root(target)["timezone"]) == "America/New_York"


@pytest.mark.parametrize("form", FORMATS)
def test_an_offset_clock_stamps_each_time_with_that_offset(tmp_path, form):
    source = products.source(tmp_path / "source.nc", times=TIMES)
    target = tmp_path / f"out.{form}"
    deliver(source, form, target, request(clock="-05:00"), run_context=products.RUN)
    text = target.read_text(encoding="utf-8")
    if form == "csv":
        lines = text.splitlines()
        column = lines[0].split(",").index("time")
        stamps = [line.split(",")[column] for line in lines[1:]]
    else:
        stamps = [record["time"] for record in json.loads(text)]
    assert stamps == [
        "2023-12-31T19:00:00-05:00",
        "2023-12-31T20:00:00-05:00",
        "2023-12-31T21:00:00-05:00",
    ]
    assert list(reader(form)(target).indexes["time"]) == list(TIMES)


@pytest.mark.parametrize("form", FORMATS)
def test_a_missing_reading_and_a_measured_zero_stay_apart_without_a_run_period(tmp_path, form):
    water = np.array([[0.0], [np.nan], [0.0]])
    source = products.source(tmp_path / "source.nc", rows={"water": water}, times=TIMES)
    target = tmp_path / f"out.{form}"
    deliver(source, form, target, request(), run_context=products.RUN)

    text = target.read_text(encoding="utf-8")
    if form == "csv":
        lines = text.splitlines()
        assert lines[0] == "time,feature_id,water"
        assert not any(line.startswith((";", "#")) for line in lines)
        assert [line.split(",")[2] for line in lines[1:]] == ["0.0", "", "0.0"]
    else:
        records = json.loads(text)
        assert isinstance(records, list) and all(isinstance(record, dict) for record in records)
        assert [record["water"] for record in records] == [0.0, None, 0.0]
    back = reader(form)(target)
    assert list(back.data_vars) == ["water"]
    values = back["water"].values[:, 0]
    assert values[0] == 0.0 and np.isnan(values[1]) and values[2] == 0.0
    assert [step["decision"] for step in json.loads(root(target)["step_list"])] == [
        "delivery_form",
        "delivery_units",
        "delivery_clock",
    ]


@pytest.mark.parametrize("form", FORMATS)
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("run_period", ["2024-01-01 00:00", "2024-01-01 02:00"]),
        ("missing_inside", "interpolate"),
        ("missing_ends", "hold"),
    ],
)
def test_a_run_period_or_treatment_is_an_unknown_key_for_the_table_forms(tmp_path, form, key, value):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / f"out.{form}"
    with pytest.raises(DeliveryError, match=key):
        deliver(source, form, target, request(**{key: value}), run_context=products.RUN)
    assert not target.exists()


@pytest.mark.parametrize("form", FORMATS)
def test_an_infinite_value_is_refused_in_both_forms(tmp_path, form):
    source = products.source(tmp_path / "source.nc", rows={"water": [[1.0], [np.inf], [3.0]]})
    target = tmp_path / f"out.{form}"
    before = sorted(path.name for path in tmp_path.iterdir())
    with pytest.raises(DeliveryError, match="infinite"):
        deliver(source, form, target, request(), run_context=products.RUN)
    assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


@pytest.mark.parametrize("form", FORMATS)
@pytest.mark.parametrize("kind", ["variable", "mark"])
def test_a_column_named_feature_id_is_refused(tmp_path, form, kind):
    if kind == "variable":
        source = products.source(tmp_path / "source.nc", rows={"feature_id": [[1.0], [2.0], [3.0]]})
    else:
        source = products.source(
            tmp_path / "source.nc",
            marks={"feature_id": (("time", "feature"), np.array([[1.0], [2.0], [3.0]]))},
        )
    target = tmp_path / f"out.{form}"
    before = sorted(path.name for path in tmp_path.iterdir())
    with pytest.raises(DeliveryError, match="feature_id"):
        deliver(source, form, target, request(), run_context=products.RUN)
    assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_rows_builds_the_table_both_forms_use():
    times = pd.DatetimeIndex(pd.to_datetime(["2024-01-01 00:00", "2024-01-01 01:00"]))
    data = xr.Dataset(
        {"water": (("time", "feature"), np.array([[1.0, np.nan], [2.0, 3.0]]))},
        coords={
            "time": times,
            "feature": ["0012", "B"],
            "preliminary": (("time", "feature"), np.array([[True, False], [False, True]])),
            "longitude": ("feature", [-76.33, -76.34]),
        },
    )
    frame = tables.rows(data, "-05:00")
    assert list(frame.columns) == ["time", "feature_id", "water", "longitude", "preliminary"]
    assert frame["time"].tolist() == [
        "2023-12-31T19:00:00-05:00",
        "2023-12-31T19:00:00-05:00",
        "2023-12-31T20:00:00-05:00",
        "2023-12-31T20:00:00-05:00",
    ]
    assert frame["feature_id"].tolist() == ["0012", "B", "0012", "B"]
    assert frame["water"].iloc[0] == 1.0 and np.isnan(frame["water"].iloc[1])
    assert frame["water"].iloc[2] == 2.0 and frame["water"].iloc[3] == 3.0
    assert frame["longitude"].tolist() == [-76.33, -76.34, -76.33, -76.34]
    assert frame["preliminary"].tolist() == [True, False, False, True]
    with pytest.raises(DeliveryError, match="clock"):
        tables.rows(data, "Mars")


def test_rows_refuses_an_infinite_mark():
    data = xr.Dataset(
        {"water": (("time", "feature"), np.array([[1.0], [2.0], [3.0]]))},
        coords={"time": TIMES, "feature": ["A"], "longitude": ("feature", [np.inf])},
    )
    with pytest.raises(DeliveryError, match="infinite"):
        tables.rows(data, "UTC")


def test_the_profile_declares_csv_and_json_as_sidecar_only_tables():
    profile = load_profile()
    assert set(tables.FORMS) == set(FORMATS)
    for form in FORMATS:
        entry = profile.formats[form]
        assert entry.channel_class == "sidecar_only"
        assert entry.writer == f"hydro_fetch.delivery.tables:write_{form}"
        assert entry.reader == f"hydro_fetch.delivery.tables:read_{form}"
        spec = tables.FORMS[form]
        assert not spec.fills_gaps and not spec.fixed_offset
        assert spec.name_length is None and spec.settings == () and spec.check is None
