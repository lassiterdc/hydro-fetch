"""The entry that writes: one product of a run of days, its map, and what is refused."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pytest
from shapely.geometry import Polygon

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.identity import reconstruct_identity
from hydro_fetch.reduction import reduce as module
from hydro_fetch.reduction.apply import ReductionError
from tests.reduction import products as made
from tests.reduction.products import GRID, MRMS, RUN, cell_box, day, features, gridded, hours, load, requested, way

RAIN = np.random.default_rng(5).random((72, GRID.ny, GRID.nx)).astype("float32") * 10
RAIN[3, 2, 2] = np.nan
MARK = (np.arange(72 * GRID.ny * GRID.nx) % 3).astype("int8").reshape(RAIN.shape)
PRESENT = (np.arange(72) % 2).astype(bool)
ATTRS = {"how": {"flag_values": np.array([0, 1, 2], dtype="int8"), "flag_meanings": "scaled filled none"}}

GAGES = features({"north": cell_box(1, 3).centroid, "south": cell_box(2, 0).centroid})
AREAS = features(
    {
        "s1": cell_box(2.1, 2.1, 0.3, 0.3),
        "s2": cell_box(2.5, 2.1, 0.3, 0.3),
        "s3": cell_box(2.1, 2.5, 0.3, 0.3),
        "watershed": cell_box(1.5, 1.5, 1.0, 1.0),
    }
)


def days_of(tmp_path, count: int = 3, **keywords):
    """One product for each day."""
    return [
        gridded(
            tmp_path / f"d{n}.nc",
            hours(day(n + 1), 1),
            {
                "rain": (RAIN[24 * n : 24 * n + 24], "amount", "mm"),
                "how": (MARK[24 * n : 24 * n + 24], "none", "1"),
                "present": (PRESENT[24 * n : 24 * n + 24], "none", "1"),
            },
            attrs=ATTRS,
            **keywords,
        )
        for n in range(count)
    ]


def run(parents, step, given, target, last: int = 3, *, grid=GRID, lost=(), memory: int = 8000, format="netcdf"):
    days = (day(1), day(last))
    return module.reduce(
        parents,
        step,
        given,
        grid,
        target,
        format=format,
        days=days,
        requested_extent=requested(days),
        lost_days={made.AORC: list(lost)},
        run_context=RUN,
        memory=memory,
    )


def record(data, name: str):
    return json.loads(data[f"hf_{name}"].values.item())


def recomputed(data, values: np.ndarray, grid=GRID) -> np.ndarray:
    """Work the values out again from the map in the product and its input."""
    dx, dy = (grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny
    column = np.rint((data["map_x"].values - grid.x[0]) / dx - 0.5).astype(int)
    row = np.rint((data["map_y"].values - grid.y[0]) / dy - 0.5).astype(int)
    out = np.full((len(values), data.sizes["feature"]), np.nan)
    for index, name in enumerate(data["feature"].values):
        mine = data["map_feature"].values == name
        cells = values[:, row[mine], column[mine]]
        weight = data["map_weight"].values[mine] * ~np.isnan(cells)
        out[:, index] = np.nansum(weight * cells, axis=1) / weight.sum(axis=1)
    return out


@pytest.mark.parametrize(
    ("option", "given", "product_class"),
    [("one_cell", GAGES, "time_series"), ("one_cell", AREAS, "area_series"), ("area_mean", AREAS, "area_series")],
)
def test_three_days_give_a_series_for_each_feature_with_its_map(tmp_path, option, given, product_class):
    out = run(days_of(tmp_path), way(option, given), given, tmp_path / "out.nc")
    data = load(out)
    assert data["feature"].values.tolist() == list(given.names)
    assert record(data, "product_class") == product_class
    assert record(data, "feature_id") == list(given.names)
    assert record(data, "feature_authority") == "the test"
    assert record(data, "crs") == "EPSG:4326"
    assert record(data, "quantity_kind")["rain"] == "amount"
    assert record(data, "units")["rain_area_share"] == "1"
    assert record(data, "retrieved_span")["valid_time"] == ["2026-01-01T01:00:00Z", "2026-01-04T00:00:00Z"]
    assert data["rain"].dtype == np.float32 and data.sizes["time"] == 72
    assert ("feature_area" in data.coords) == (product_class == "area_series")
    assert data["map_x"].attrs["crs"] == "EPSG:4326"
    np.testing.assert_allclose(data["rain"].values, recomputed(data, RAIN.astype("float64")), rtol=1e-6)
    assert [s.option for s in reconstruct_identity(out).steps] == [option]
    if option == "one_cell":
        np.testing.assert_array_equal(data["how"].values[:, 0], MARK[:, *_cell(data, 0)])
    else:
        assert {"how_scaled_share", "how_filled_share", "how_none_share"} <= set(data.data_vars)
    np.testing.assert_array_equal(data["present"].values, PRESENT)


def _cell(data, index: int) -> tuple[int, int]:
    name = data["feature"].values[index]
    at = np.flatnonzero(data["map_feature"].values == name)[0]
    dx, dy = (GRID.x[1] - GRID.x[0]) / GRID.nx, (GRID.y[1] - GRID.y[0]) / GRID.ny
    return (
        int((data["map_y"].values[at] - GRID.y[0]) / dy),
        int((data["map_x"].values[at] - GRID.x[0]) / dx),
    )


def test_blocks_runs_and_a_larger_input_change_no_bit(tmp_path, monkeypatch):
    parents = days_of(tmp_path)
    step = way("area_mean", AREAS)
    three = load(run(parents, step, AREAS, tmp_path / "three.nc"))
    two = load(run(parents[:2], step, AREAS, tmp_path / "two.nc", 2))
    monkeypatch.setattr(module, "BLOCK_BYTES", 8 * 20 * 7)
    blocks = load(run(parents, step, AREAS, tmp_path / "blocks", memory=0, format="zarr"))
    for name in three.data_vars:
        if name.startswith("hf_"):
            continue
        np.testing.assert_array_equal(three[name].values[:48], two[name].values)
        np.testing.assert_array_equal(three[name].values, blocks[name].values)
    cut = days_of(_folder(tmp_path, "cut"), columns=slice(1, 4), rows=slice(1, 4))
    smaller = load(run(cut, step, AREAS, tmp_path / "smaller.nc"))
    np.testing.assert_array_equal(smaller["rain"].values, three["rain"].values)


def _folder(tmp_path, name: str):
    folder = tmp_path / name
    folder.mkdir()
    return folder


def test_a_lost_day_and_an_absent_time_stay_on_the_axis_and_are_missing(tmp_path):
    parents = days_of(tmp_path, 1)
    # The second day has no product; the third one lacks its first hour.
    parents.append(
        gridded(
            tmp_path / "d3.nc",
            hours(day(3), 1)[1:],
            {
                "rain": (RAIN[49:], "amount", "mm"),
                "how": (MARK[49:], "none", "1"),
                "present": (PRESENT[49:], "none", "1"),
            },
            attrs=ATTRS,
        )
    )
    out = load(run(parents, way("one_cell", GAGES), GAGES, tmp_path / "out.nc", lost=[day(2)]))
    assert out.sizes["time"] == 72
    gone = np.r_[24:49]
    assert np.isnan(out["rain"].values[gone]).all()
    assert (out["rain_area_share"].values[gone] == 0).all() and (out["rain_time_share"].values[gone] == 0).all()
    assert np.isnan(out["how"].values[gone]).all() and np.isnan(out["present"].values[gone]).all()
    assert record(out, "lost_days") == [{"dataset": "aorc", "day": "2026-01-02"}]


def test_a_day_listed_as_lost_is_missing_also_when_a_parent_holds_it(tmp_path):
    parents = days_of(tmp_path, 1)
    parents.append(
        gridded(
            tmp_path / "lost.nc",
            hours(day(2), 1),
            {
                "rain": (RAIN[24:48], "amount", "mm"),
                "how": (MARK[24:48], "none", "1"),
                "present": (PRESENT[24:48], "none", "1"),
            },
            attrs=ATTRS,
            lost=[day(2)],
        )
    )
    out = load(run(parents, way("one_cell", GAGES), GAGES, tmp_path / "out.nc", 2, lost=[day(2)]))
    assert np.isnan(out["rain"].values[24:]).all() and not np.isnan(out["rain"].values[:24]).all()


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (lambda p, t: [p[0], p[0], p[1], p[2]], "held by an earlier parent"),
        (lambda p, t: [p[0], p[2]], "no parent holds the day 2026-01-02"),
        (
            lambda p, t: [*p[:2], gridded(t / "other.nc", hours(day(3), 1), {"rain": (RAIN[48:], "amount", "mm")})],
            "other facts",
        ),
    ],
    ids=["overlap", "gap", "other make"],
)
def test_parents_that_do_not_follow_each_other_leave_nothing(tmp_path, build, message):
    parents = build(days_of(tmp_path), tmp_path)
    with pytest.raises(ReductionError, match=message):
        run(parents, way("one_cell", GAGES), GAGES, tmp_path / "out.nc")
    assert not list(tmp_path.glob("out*"))


def test_a_missing_cell_is_named_with_its_feature(tmp_path):
    parents = days_of(tmp_path, columns=slice(2, 6))
    with pytest.raises(ReductionError, match=r"\(1, 3\).*north"):
        run(parents, way("one_cell", GAGES), GAGES, tmp_path / "out.nc")
    assert not list(tmp_path.glob("out*"))


def test_cells_a_and_b_with_the_centre_in_a(tmp_path):
    over = features({"f": cell_box(0.2, 0.2, 1.2, 0.5)})
    only_a = days_of(tmp_path, columns=slice(0, 1))
    one = load(run(only_a, way("one_cell", over), over, tmp_path / "one.nc"))
    np.testing.assert_array_equal(one["rain"].values[:, 0], RAIN[:, 0, 0])
    with pytest.raises(ReductionError, match="lacks the cell"):
        run(only_a, way("area_mean", over), over, tmp_path / "mean.nc")
    both = days_of(_folder(tmp_path, "both"), columns=slice(0, 2))
    for option in ("one_cell", "area_mean"):
        run(both, way(option, over), over, tmp_path / f"{option}.both.nc")


def test_a_second_grid_has_the_same_names_in_the_same_order(tmp_path):
    step = way("area_mean", AREAS)
    first = load(run(days_of(tmp_path), step, AREAS, tmp_path / "a.nc"))
    other = replace(GRID, nx=12, ny=10)
    parents = [
        gridded(
            tmp_path / f"fine{n}.nc",
            hours(day(n + 1), 1),
            {"rainfall": (np.ones((24, 10, 12), dtype="float32"), "amount", "mm")},
            grid=other,
            dataset=MRMS,
        )
        for n in range(3)
    ]
    second = load(
        module.reduce(
            parents,
            step,
            AREAS,
            other,
            tmp_path / "b.nc",
            format="netcdf",
            days=(day(1), day(3)),
            requested_extent=requested((day(1), day(3))),
            lost_days={},
            run_context=RUN,
            memory=8000,
        )
    )
    assert second["feature"].values.tolist() == first["feature"].values.tolist()


def test_a_rate_at_instants_keeps_its_kind_unit_step_and_stamps(tmp_path):
    times = hours(day(1), 1) - np.timedelta64(1, "h")
    parent = gridded(
        tmp_path / "rate.nc", times, {"rain": (RAIN[:24], "rate", "mm/h")}, position="instantaneous", dataset=made.RATE
    )
    out = load(run([parent], way("one_cell", GAGES), GAGES, tmp_path / "out.nc", 1))
    assert [record(out, k) for k in ("quantity_kind", "units", "timestep", "time_stamp_position")] == [
        {"rain": "rate", "rain_area_share": "none", "rain_time_share": "none"},
        {"rain": "mm/h", "rain_area_share": "1", "rain_time_share": "1"},
        "PT1H",
        "instantaneous",
    ]
    np.testing.assert_array_equal(out["time"].values, times)


@pytest.mark.parametrize(
    ("given", "message"),
    [
        (replace(GAGES, names=("north", "north")), "occurs 2 times"),
        (replace(GAGES, names=("", "south")), "the name is empty"),
        (
            features({"x": Polygon([(-76.30, 36.84), (-76.28, 36.86), (-76.28, 36.84), (-76.30, 36.86)])}),
            "does not form one shape|crosses itself",
        ),
    ],
    ids=["repeated", "empty", "crossed"],
)
def test_features_handed_in_are_refused_before_a_parent_is_opened(tmp_path, given, message):
    step = way("one_cell", replace(given, digest=made.digest(given.names, given.shapes)))
    with pytest.raises(ConfigurationError, match=message):
        run([tmp_path / "no such file.nc"], step, given, tmp_path / "out.nc")


def test_a_wrong_digest_and_mixed_kinds_are_refused_before_a_parent_is_opened(tmp_path):
    missing = [tmp_path / "no such file.nc"]
    with pytest.raises(ReductionError, match="digest"):
        run(missing, way("one_cell", replace(GAGES, digest="x")), GAGES, tmp_path / "out.nc")
    mixed = features({"p": cell_box(1, 1).centroid, "a": cell_box(2, 2)})
    with pytest.raises(ReductionError, match="mix points and areas"):
        run(missing, way("one_cell", mixed), mixed, tmp_path / "out.nc")
