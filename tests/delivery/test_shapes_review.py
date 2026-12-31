"""Reviewer's probes of the shapefile form."""

from __future__ import annotations

from pathlib import Path

import geopandas
import numpy as np
import pytest

from hydro_fetch.delivery import shapes
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options
from hydro_fetch.product.record import SIDECAR_SUFFIX

from . import products

FEATURES = ("A", "B")
WATER = np.array([[0.0, 1.0], [2.0, 3.0], [4.0, 5.0]])
POSITION = {
    "longitude": ("feature", np.array([-76.33, -76.34])),
    "latitude": ("feature", np.array([38.1, 38.2])),
}
REQUEST = {"units": "m", "clock": "UTC"}


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def delivered(tmp_path, rows=None, marks=None):
    source = products.source(
        tmp_path / "source.nc", rows=rows or {"water": WATER}, features=FEATURES, marks=marks or POSITION
    )
    target = tmp_path / "out.shapefile"
    deliver(source, "shapefile", target, REQUEST, run_context=products.RUN)
    return target


def test_a_variable_cut_to_latitude_does_not_take_the_place_of_the_position(tmp_path):
    target = delivered(tmp_path, rows={"water": WATER, "latitude_error": WATER})
    frame = geopandas.read_file(target / "series.shp")
    assert sorted(set(frame.geometry.y)) == [38.1, 38.2]
    back = shapes.read_shapefile(target)
    assert back["latitude"].values.tolist() == [38.1, 38.2]
    assert np.array_equal(back["latitude_error"].transpose("time", "feature").values, WATER)


@pytest.mark.parametrize("value", [1 / 3, 1e30])
def test_a_float_mark_is_returned_exactly_or_refused(tmp_path, value):
    score = np.full((3, 2), value)
    marks = {**POSITION, "score": (("time", "feature"), score)}
    try:
        target = delivered(tmp_path, marks=marks)
    except shapes.DeliveryError:
        assert not (tmp_path / "out.shapefile").exists()
        return
    back = shapes.read_shapefile(target)
    got = np.asarray(back["score"].transpose("time", "feature").values, dtype="float64")
    assert np.array_equal(got, score)


def test_a_position_that_moves_is_returned_or_refused(tmp_path):
    longitude = np.array([[-76.0, -77.0], [-76.1, -77.1], [-76.2, -77.2]])
    marks = {**POSITION, "longitude": (("time", "feature"), longitude)}
    try:
        target = delivered(tmp_path, marks=marks)
    except shapes.DeliveryError:
        return
    back = shapes.read_shapefile(target)
    assert back["longitude"].values.size == longitude.size


def test_a_missing_position_is_refused(tmp_path):
    marks = {**POSITION, "latitude": ("feature", np.array([38.1, np.nan]))}
    with pytest.raises(shapes.DeliveryError, match="latitude"):
        delivered(tmp_path, marks=marks)
    assert not (tmp_path / "out.shapefile").exists()
    assert not Path(str(tmp_path / "out.shapefile") + SIDECAR_SUFFIX).exists()


def test_a_datetime_mark_keeps_its_time_of_day(tmp_path):
    issued = np.full((3, 2), np.datetime64("2024-01-01T13:45:00", "ns"))
    marks = {**POSITION, "issued": (("time", "feature"), issued)}
    try:
        target = delivered(tmp_path, marks=marks)
    except shapes.DeliveryError:
        return
    back = shapes.read_shapefile(target)
    assert "13:45" in str(back["issued"].values[0, 0])


def test_an_empty_text_mark_reads_back_as_empty_text(tmp_path):
    flags = np.array([["", "e"]] * 3, dtype=object)
    target = delivered(tmp_path, marks={**POSITION, "flags": (("time", "feature"), flags)})
    back = shapes.read_shapefile(target)
    assert back["flags"].transpose("time", "feature").values.tolist() == flags.tolist()
