"""Tests of the shapefile form: the points, the number and text columns, and the reader."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas
import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery import DeliveryError, shapes
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

from . import products

TIMES = pd.date_range("2024-01-01 00:00", periods=3, freq="h")
FEATURES = ("A", "0012")
WATER = np.array([[0.0, 1 / 3], [np.nan, -0.30000000000000004], [2.5, 0.0]])
TINY = np.array([[1e-10 / 3, 0.0], [1.0, 1.0], [2.0, 2.0]])
POSITION = {
    "longitude": ("feature", np.array([-76.33, -76.34])),
    "latitude": ("feature", np.array([38.1, 38.2])),
}
ONE = {"longitude": ("feature", np.array([-76.33])), "latitude": ("feature", np.array([38.1]))}
TEXTS = np.array(
    [
        ["0.0", "0.3333333333333333"],
        ["", "-0.30000000000000004"],
        ["2.5", "0.0"],
    ],
    dtype=object,
)


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def request(**overrides):
    out = {"units": "m", "clock": "UTC"}
    out.update(overrides)
    return out


def root(target):
    text = Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    return next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)


def delivered(tmp_path, target_name="out.shapefile", **kwargs):
    rows = kwargs.pop("rows", {"water": WATER})
    marks = kwargs.pop("marks", POSITION)
    features = kwargs.pop("features", FEATURES)
    source = products.source(tmp_path / "source.nc", rows=rows, features=features, marks=marks, **kwargs)
    target = tmp_path / target_name
    deliver(source, "shapefile", target, request(), run_context=products.RUN)
    return target


def test_the_shapefile_is_a_directory_and_reads_back_the_values_and_stamps(tmp_path):
    target = delivered(tmp_path)
    assert target.is_dir()
    assert sorted(path.name for path in target.iterdir()) == [
        "series.cpg",
        "series.dbf",
        "series.prj",
        "series.shp",
        "series.shx",
    ]
    back = shapes.read_shapefile(target)
    assert list(back.data_vars) == ["water"]
    assert list(back["feature"].values) == list(FEATURES)
    assert list(back.indexes["time"]) == list(TIMES)
    values = back["water"].transpose("time", "feature").values
    assert np.array_equal(values, WATER, equal_nan=True)
    assert back["water"].attrs == {"units": "m"}


def test_a_third_and_a_third_of_1e_10_read_back_exactly(tmp_path):
    target = delivered(tmp_path, rows={"water": WATER, "tiny": TINY})
    back = shapes.read_shapefile(target)
    assert np.array_equal(back["water"].transpose("time", "feature").values, WATER, equal_nan=True)
    assert np.array_equal(back["tiny"].transpose("time", "feature").values, TINY)


def test_the_number_column_agrees_with_the_text_column(tmp_path):
    target = delivered(tmp_path)
    frame = geopandas.read_file(target / "series.shp")
    numbers = frame["water"].to_numpy(dtype="float64")
    texts = np.array([np.nan if value is None else float(value) for value in frame["water_t"]])
    assert np.array_equal(np.isnan(numbers), np.isnan(texts))
    kept = ~np.isnan(texts)
    change = np.abs(numbers[kept] - texts[kept])
    assert np.all((change <= 1e-15) | (change <= 1e-14 * np.abs(texts[kept])))
    assert numbers[1] == 0.333333333333333 and texts[1] == 1 / 3


def test_the_text_column_holds_each_value_as_its_shortest_exact_text(tmp_path):
    target = delivered(tmp_path)
    frame = geopandas.read_file(target / "series.shp")
    written = frame["water_t"].fillna("").to_numpy(dtype=object).reshape(WATER.shape)
    assert written.tolist() == TEXTS.tolist()


def test_a_missing_reading_and_a_zero_stay_apart(tmp_path):
    target = delivered(tmp_path, rows={"water": np.array([[0.0], [np.nan], [0.0]])}, marks=ONE, features=("A",))
    frame = geopandas.read_file(target / "series.shp")
    assert list(frame["water_t"].fillna("")) == ["0.0", "", "0.0"]
    assert np.isnan(frame["water"].to_numpy()[1])
    back = shapes.read_shapefile(target)
    values = back["water"].values[:, 0]
    assert values[0] == 0.0 and np.isnan(values[1]) and values[2] == 0.0


def test_x_is_the_longitude_y_the_latitude_and_the_file_states_the_coordinate_system(tmp_path):
    target = delivered(tmp_path)
    frame = geopandas.read_file(target / "series.shp")
    assert frame.crs is not None
    assert frame.crs.to_string() == "EPSG:4326"
    assert sorted(set(frame.geometry.x)) == [-76.34, -76.33]
    assert sorted(set(frame.geometry.y)) == [38.1, 38.2]
    by_feature = frame.drop_duplicates("feature_id").set_index("feature_id")
    for index, feature in enumerate(FEATURES):
        point = by_feature.loc[feature, "geometry"]
        assert point.x == POSITION["longitude"][1][index]
        assert point.y == POSITION["latitude"][1][index]
    back = shapes.read_shapefile(target)
    assert back["longitude"].dims == ("feature",)
    assert back["latitude"].dims == ("feature",)
    assert back["longitude"].values.tolist() == POSITION["longitude"][1].tolist()
    assert back["latitude"].values.tolist() == POSITION["latitude"][1].tolist()


def test_a_product_without_positions_is_refused(tmp_path):
    source = products.source(tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES)
    target = tmp_path / "out.shapefile"
    before = sorted(path.name for path in tmp_path.iterdir())
    with pytest.raises(DeliveryError, match="longitude"):
        deliver(source, "shapefile", target, request(), run_context=products.RUN)
    assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_a_value_of_1e30_and_an_infinite_value_are_refused_and_no_file_is_left(tmp_path):
    for name, value in (("big", 1e30), ("inf", np.inf)):
        source = products.source(tmp_path / f"{name}.nc", rows={"water": np.array([[1.0], [value], [3.0]])}, marks=ONE)
        target = tmp_path / name
        before = sorted(path.name for path in tmp_path.iterdir())
        with pytest.raises(DeliveryError, match="water"):
            deliver(source, "shapefile", target, request(), run_context=products.RUN)
        assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()
        assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_a_text_longer_than_254_bytes_is_refused(tmp_path):
    marks = {**POSITION, "flags": (("time", "feature"), np.array([["a", "b"]] * 3, dtype=object))}
    marks["flags"] = (("time", "feature"), np.array([["a", "b"], ["a", "b"], ["x" * 255, "b"]], dtype=object))
    source = products.source(tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES, marks=marks)
    target = tmp_path / "out.shapefile"
    before = sorted(path.name for path in tmp_path.iterdir())
    with pytest.raises(DeliveryError, match="flags"):
        deliver(source, "shapefile", target, request(), run_context=products.RUN)
    assert not target.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_a_driver_that_renames_a_column_makes_the_delivery_fail(tmp_path, monkeypatch):
    real = geopandas.GeoDataFrame.to_file

    def renaming(self, filename, *args, **kwargs):
        return real(self.rename(columns={"water": "water_1"}), filename, *args, **kwargs)

    monkeypatch.setattr(geopandas.GeoDataFrame, "to_file", renaming)
    source = products.source(tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES, marks=POSITION)
    target = tmp_path / "out.shapefile"
    with pytest.raises(DeliveryError, match="water_1"):
        deliver(source, "shapefile", target, request(), run_context=products.RUN)
    assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()


def test_the_record_holds_each_short_name_with_its_full_name(tmp_path):
    target = delivered(tmp_path, rows={"water": WATER, "water_surface_elevation": WATER})
    step = json.loads(root(target)["step_list"])[-1]
    assert step["decision"] == "delivery_names"
    columns = step["settings"]["columns"]
    assert step["settings"]["suffix"] == "_t"
    assert columns == {
        "water": "water",
        "water_su": "water_surface_elevation",
        "latitude": "latitude",
        "longitude": "longitude",
    }
    assert sorted(step["final"]["variables"]) == ["water", "water_su"]
    frame = geopandas.read_file(target / "series.shp")
    assert [name for name in frame.columns if name != "geometry"] == [
        "time",
        "feature_id",
        "water",
        "water_t",
        "water_su",
        "water_su_t",
    ]


def test_names_with_accented_letters_chinese_characters_and_an_emoji_stand_as_recorded(tmp_path):
    names = ["température", "水位", "🌊🌊🌊"]
    rows = {"water": WATER, **dict.fromkeys(names, WATER)}
    target = delivered(tmp_path, rows=rows)
    record = json.loads(root(target)["step_list"])[-1]["settings"]["columns"]
    frame = geopandas.read_file(target / "series.shp")
    columns = [name for name in frame.columns if name not in ("geometry", "time", "feature_id")]
    for short in record:
        if short in ("longitude", "latitude"):
            continue
        assert short in columns
        assert len(short.encode("utf-8")) <= 10
    for name in names:
        short = next(short for short, full in record.items() if full == name)
        assert len(short.encode("utf-8")) <= 8
        assert name.startswith(short)
        assert short + "_t" in columns
        assert frame[short + "_t"].fillna("").tolist() == TEXTS.reshape(-1).tolist()
    back = shapes.read_shapefile(target)
    assert set(map(str, back.data_vars)) == {"water", *names}
    for name in names:
        assert np.array_equal(back[name].transpose("time", "feature").values, WATER, equal_nan=True)


def test_marks_keep_their_values(tmp_path):
    marks = {
        **POSITION,
        "preliminary": (("time", "feature"), np.array([[True, False], [False, True], [True, False]])),
        "flags": (("time", "feature"), np.array([["0,1", ""], ["x", "y"], ["", "z"]], dtype=object)),
    }
    target = delivered(tmp_path, marks=marks)
    back = shapes.read_shapefile(target)
    assert {"preliminary", "flags"} <= set(map(str, back.coords))
    assert back["preliminary"].transpose("time", "feature").values.tolist() == [
        [True, False],
        [False, True],
        [True, False],
    ]
    flags = back["flags"].transpose("time", "feature").values
    assert flags.tolist() == [["0,1", ""], ["x", "y"], ["", "z"]]
    assert flags[0, 0] == "0,1" and flags[1, 1] == "y" and flags[2, 0] == ""


def test_a_run_period_or_treatment_is_an_unknown_key_for_the_shapefile(tmp_path):
    source = products.source(tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES, marks=POSITION)
    target = tmp_path / "out.shapefile"
    with pytest.raises(DeliveryError, match="run_period"):
        deliver(
            source,
            "shapefile",
            target,
            request(run_period=["2024-01-01 00:00", "2024-01-01 02:00"]),
            run_context=products.RUN,
        )
    assert not target.exists()


def test_the_writer_takes_only_a_product_that_states_a_position():
    data = xr.Dataset(
        {"water": (("time", "feature"), np.ones((2, 1)))},
        coords={"time": TIMES[:2], "feature": ["A"]},
    )
    with pytest.raises(DeliveryError, match="longitude"):
        shapes.check(data, {}, {"units": "m", "clock": "UTC"})


def test_a_variable_cut_to_the_name_of_a_position_leaves_the_position_in_place(tmp_path):
    target = delivered(tmp_path, rows={"water": WATER, "latitude_error": WATER})
    frame = geopandas.read_file(target / "series.shp")
    assert sorted(set(frame.geometry.y)) == [38.1, 38.2]
    back = shapes.read_shapefile(target)
    assert back["latitude"].values.tolist() == [38.1, 38.2]
    assert np.array_equal(back["latitude_error"].transpose("time", "feature").values, WATER, equal_nan=True)


@pytest.mark.parametrize("value", [1 / 3, 1e30])
def test_a_number_mark_is_kept_exactly_or_refused(tmp_path, value):
    marks = {**POSITION, "score": (("time", "feature"), np.full(WATER.shape, value))}
    source = products.source(tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES, marks=marks)
    target = tmp_path / "out.shapefile"
    with pytest.raises(DeliveryError, match="score"):
        deliver(source, "shapefile", target, request(), run_context=products.RUN)
    assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()


def test_a_position_that_moves_is_returned_on_time_and_feature(tmp_path):
    longitude = np.array([[-76.0, -77.0], [-76.1, -77.1], [-76.2, -77.2]])
    target = delivered(tmp_path, marks={**POSITION, "longitude": (("time", "feature"), longitude)})
    back = shapes.read_shapefile(target)
    assert back["longitude"].dims == ("time", "feature")
    assert np.array_equal(back["longitude"].transpose("time", "feature").values, longitude)
    assert back["latitude"].dims == ("feature",)
    assert back["latitude"].values.tolist() == [38.1, 38.2]


def test_a_position_that_is_not_a_number_is_refused(tmp_path):
    marks = {**POSITION, "latitude": ("feature", np.array([38.1, np.nan]))}
    source = products.source(tmp_path / "source.nc", rows={"water": WATER}, features=FEATURES, marks=marks)
    target = tmp_path / "out.shapefile"
    with pytest.raises(DeliveryError, match=r"latitude.*'0012'"):
        deliver(source, "shapefile", target, request(), run_context=products.RUN)
    assert not target.exists() and not Path(str(target) + SIDECAR_SUFFIX).exists()


def test_an_empty_text_mark_comes_back_as_empty_text(tmp_path):
    flags = np.array([["", "e"]] * 3, dtype=object)
    target = delivered(tmp_path, marks={**POSITION, "flags": (("time", "feature"), flags)})
    back = shapes.read_shapefile(target)
    assert back["flags"].transpose("time", "feature").values.tolist() == flags.tolist()


def test_the_profile_declares_the_shapefile_as_a_sidecar_only_form():
    profile = load_profile()
    assert set(shapes.FORMS) == set(shapes.FORMATS)
    entry = profile.formats["shapefile"]
    assert entry.channel_class == "sidecar_only"
    assert entry.writer == "hydro_fetch.delivery.shapes:write_shapefile"
    assert entry.reader == "hydro_fetch.delivery.shapes:read_shapefile"
    spec = shapes.FORMS["shapefile"]
    assert not spec.fills_gaps and not spec.fixed_offset
    assert spec.name_length == 10 and spec.settings == () and spec.check is not None
