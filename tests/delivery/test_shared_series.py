"""Tests of delivering a reduced product: shared SWMM files, their table, and shares beside values."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.delivery import header, shapes, swmm_series, tables
from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.delivery.deliver import deliver, misfits
from hydro_fetch.product import options
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

from . import products

NAN = float("nan")
RAIN = {
    "units": "mm",
    "clock": "UTC",
    "run_period": ["2024-01-01 00:00", "2024-01-01 03:00"],
    "use": "rainfall",
    "missing_inside": "dry",
    "missing_ends": "dry",
}


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def reduced(path, entries, values, shares=None, *, product_class="area_series"):
    """Emit a reduced product.

    `entries` maps a feature to its map entries ``(x, weight, inside)`` and `values` to its series.
    """
    names = tuple(entries)
    flat = [(name, *entry) for name in names for entry in entries[name]]
    columns = np.array([values[name] for name in names], dtype="float64").T
    measured = np.array([(shares or {}).get(name, [1.0] * 3) for name in names], dtype="float64").T
    return products.source(
        path,
        {"rain": columns, "rain_area_share": measured},
        features=names,
        units={"rain": "mm", "rain_area_share": "1"},
        quantity="rain",
        quantity_kind={"rain": "amount", "rain_area_share": "none"},
        time_stamp_position="interval_start",
        datum=None,
        product_class=product_class,
        marks={
            "longitude": ("feature", np.linspace(-84.9, -84.1, len(names))),
            "latitude": ("feature", np.full(len(names), 30.5)),
            "map_feature": ("map_entry", [item[0] for item in flat]),
            "map_x": ("map_entry", [item[1] for item in flat]),
            "map_y": ("map_entry", np.zeros(len(flat))),
            "map_weight": ("map_entry", [item[2] for item in flat]),
            "map_cell_inside": ("map_entry", np.array([item[3] for item in flat], dtype=bool)),
        },
    )


def send(source, target, form="swmm_time_series", request=RAIN, **kwargs):
    return deliver(source, form, target, request, run_context=products.RUN, **kwargs)


def table(target):
    return (Path(target) / "features.csv").read_text(encoding="utf-8").splitlines()


def facts(target, name):
    return header.parse((Path(target) / name).read_text(encoding="utf-8").splitlines())


def test_features_of_one_cell_share_a_file_and_the_table_names_it(tmp_path):
    entries = {"a,1": [(0.5, 1.0, False)], "b": [(1.5, 1.0, False)], "c": [(0.5, 1.0, False)]}
    series = {"a,1": [1.0, 2.0, 3.0], "b": [4.0, 5.0, 6.0], "c": [1.0, 2.0, 3.0]}
    source = reduced(tmp_path / "areas.nc", entries, series)
    target = send(source, tmp_path / "out")

    assert {path.name for path in target.iterdir()} == {"rain@a%2C1.dat", "rain@b.dat", "features.csv"}
    assert table(target) == [
        "variable,feature,file",
        'rain,"a,1",rain@a%2C1.dat',
        "rain,b,rain@b.dat",
        "rain,c,rain@a%2C1.dat",
    ]
    assert facts(target, "rain@a%2C1.dat")["features"] == ["a,1", "c"]
    assert facts(target, "rain@b.dat")["features"] == ["b"]
    back = swmm_series.read(target)
    assert list(back.data_vars) == ["rain"]
    assert list(back["feature"].values) == ["a,1", "b", "c"]
    for name, values in series.items():
        assert back["rain"].sel(feature=name).values.tolist() == values


def test_a_cell_and_a_polygon_inside_it_over_a_cell_measured_in_half_keep_two_files(tmp_path):
    entries = {"cell": [(0.5, 1.0, True)], "inner": [(0.5, 1.0, False)]}
    series = {"cell": [2.0, 2.0, 2.0], "inner": [NAN, NAN, NAN]}
    source = reduced(tmp_path / "areas.nc", entries, series, {"cell": [0.5] * 3, "inner": [0.0] * 3})
    target = send(source, tmp_path / "out")

    assert table(target)[1:] == ["rain,cell,rain@cell.dat", "rain,inner,rain@inner.dat"]
    back = swmm_series.read(target)
    assert back["rain"].sel(feature="cell").values.tolist() == [2.0, 2.0, 2.0]
    assert back["rain"].sel(feature="inner").values.tolist() == [0.0, 0.0, 0.0]


@pytest.mark.parametrize(
    ("entries", "values"),
    [
        # Equal maps and unequal values: no delivered value changes.
        ([[(0.5, 1.0, False)], [(0.5, 1.0, False)]], [[1.0, 2.0, 3.0], [1.0, 2.0, np.nextafter(3.0, 4.0)]]),
        # Equal values and unequal maps: another cell, weight or fact of lying inside.
        ([[(0.5, 1.0, False)], [(1.5, 1.0, False)]], [[1.0, 2.0, 3.0]] * 2),
        ([[(0.5, 0.5, False), (1.5, 0.5, False)], [(0.5, 0.25, False), (1.5, 0.75, False)]], [[1.0, 2.0, 3.0]] * 2),
        ([[(0.5, 1.0, True)], [(0.5, 1.0, False)]], [[1.0, 2.0, 3.0]] * 2),
    ],
    ids=["values", "cell", "weight", "inside"],
)
def test_features_that_differ_keep_their_own_files(tmp_path, entries, values):
    source = reduced(tmp_path / "areas.nc", dict(zip("ab", entries, strict=True)), dict(zip("ab", values, strict=True)))
    target = send(source, tmp_path / "out")

    assert table(target)[1:] == ["rain,a,rain@a.dat", "rain,b,rain@b.dat"]
    assert swmm_series.read(target)["rain"].values.T.tolist() == values


@pytest.mark.parametrize("product_class", ["area_series", "time_series"])
@pytest.mark.parametrize(
    ("form", "reader"),
    [("csv", tables.read_csv), ("json", tables.read_json), ("shapefile", shapes.read_shapefile)],
)
def test_tables_and_shapefiles_write_every_feature_with_the_shares_beside(tmp_path, form, reader, product_class):
    entries = {"a": [(0.5, 1.0, False)], "b": [(0.5, 1.0, False)]}
    series = {"a": [1.0, NAN, 3.0], "b": [1.0, NAN, 3.0]}
    shares = {"a": [1.0, 0.0, 0.75], "b": [1.0, 0.0, 0.75]}
    source = reduced(tmp_path / "areas.nc", entries, series, shares, product_class=product_class)
    request = {"units": "in", "clock": "UTC"}
    target = send(source, tmp_path / f"out.{form}", form, request)

    back = reader(target)
    assert list(back.data_vars) == ["rain"]
    assert list(back["feature"].values) == ["a", "b"]
    assert np.array_equal(back["rain"].values[:, 1], np.array([1.0, NAN, 3.0]) / 25.4, equal_nan=True)
    held = [name for name in back.coords if str(name).startswith("rain_a")]
    assert len(held) == 1
    # A CSV table has no types and gives a mark back as text.
    assert back[held[0]].values.astype("float64").T.tolist() == [shares["a"], shares["b"]]
    root = json.loads(Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8"))["@graph"]
    made = next(entity for entity in root if entity["@id"] == ROOT_ID)
    assert json.loads(made["product_class"]) == product_class
    assert misfits(source, form, target, request) == ()


def test_the_named_class_wins_over_that_of_the_product(tmp_path):
    source = reduced(tmp_path / "areas.nc", {"a": [(0.5, 1.0, False)]}, {"a": [1.0, 2.0, 3.0]})
    target = send(source, tmp_path / "out", product_class="time_series")

    assert misfits(source, "swmm_time_series", target, RAIN, product_class="time_series") == ()
    assert any(reason.startswith("product_class:") for reason in misfits(source, "swmm_time_series", target, RAIN))


def test_a_water_level_of_a_product_with_a_map_has_a_file_for_each_feature(tmp_path):
    source = products.source(
        tmp_path / "levels.nc",
        {"water": [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0]]},
        features=("a", "b"),
        marks={
            "map_feature": ("map_entry", ["a", "b"]),
            "map_x": ("map_entry", [0.5, 0.5]),
            "map_y": ("map_entry", [0.5, 0.5]),
            "map_weight": ("map_entry", [1.0, 1.0]),
            "map_cell_inside": ("map_entry", [True, True]),
        },
    )
    request = {"units": "m", "clock": "UTC", "run_period": RAIN["run_period"][:1] + ["2024-01-01 02:00"]}
    target = send(source, tmp_path / "out", request={**request, "use": "water_level", "vertical_datum": "NAVD88"})

    assert {path.name for path in target.iterdir()} == {"water@a.dat", "water@b.dat"}


@pytest.mark.parametrize(
    "rows",
    [
        ["rain,a,rain@a.dat", "rain,b,absent.dat"],
        ["rain,a,rain@a.dat", "rain,b,rain@a.dat", "rain,b,rain@a.dat"],
        ["snow,a,rain@a.dat"],
        [],
    ],
    ids=["absent-file", "repeated-series", "other-variable", "unlisted-file"],
)
def test_the_reader_refuses_a_table_that_does_not_match_the_files(tmp_path, rows):
    entries = {"a": [(0.5, 1.0, False)], "b": [(0.5, 1.0, False)]}
    source = reduced(tmp_path / "areas.nc", entries, {"a": [1.0, 2.0, 3.0], "b": [1.0, 2.0, 3.0]})
    target = send(source, tmp_path / "out")
    (target / "features.csv").write_text("\n".join(["variable,feature,file", *rows]) + "\n", encoding="utf-8")

    with pytest.raises(DeliveryError):
        swmm_series.read(target)
