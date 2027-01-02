"""The entry that writes: chains of steps, equal bits however the work is divided, and refusals."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pytest

from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.identity import reconstruct_identity
from hydro_fetch.product.options import OptionRefused, resolve
from hydro_fetch.resampling import reducers
from hydro_fetch.resampling.aggregate import aggregate
from hydro_fetch.resampling.share import ResamplingError
from tests.resampling.products import RUN, day, product, reading_of, reduce, register, requested, stamps

HOURLY = stamps("2026-01-01T00:00", "2026-01-04T00:00", 60)


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    register(tmp_path_factory.mktemp("registry"), monkeypatch)


@pytest.fixture
def rain(tmp_path):
    values = np.random.default_rng(1).random((72, 2, 2)) * 10
    values[5, 0, 0] = np.nan
    return values, [
        product(tmp_path / f"day{n}.nc", "radar", HOURLY[24 * n : 24 * n + 24], values[24 * n : 24 * n + 24], "PT1H")
        for n in range(3)
    ]


def run(parents, steps, target, days, *, format="netcdf", memory=8000):
    return aggregate(
        parents,
        steps,
        target,
        format=format,
        days=days,
        requested_extent=requested(days),
        lost_days={},
        run_context=RUN,
        memory=memory,
    )


def read(path, name):
    with open_artifact(path) as data:
        return data[name].values.copy()


def field(path, name):
    with open_artifact(path) as data:
        return json.loads(data[f"hf_{name}"].values.item())


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_product_states_its_facts_and_its_shares(tmp_path, rain, format):
    values, parents = rain
    out = run(parents, [reduce("sum", "P1D", 0.5)], tmp_path / "daily", (day(1), day(3)), format=format)

    expected = np.nansum(values.astype("float32").reshape(3, 24, 2, 2), axis=1)
    np.testing.assert_allclose(read(out, "rain"), expected, rtol=1e-6)
    assert read(out, "rain_time_share")[0, 0, 0] == 23 / 24
    assert field(out, "quantity_kind") == {"rain": "amount", "rain_time_share": "none"}
    assert field(out, "units") == {"rain": "mm", "rain_time_share": "1"}
    assert field(out, "timestep") == "P1D"
    assert field(out, "retrieved_span")["valid_time"] == ["2026-01-01T00:00:00Z", "2026-01-03T00:00:00Z"]
    assert [step.option for step in reconstruct_identity(out).steps] == ["sum"]


@pytest.mark.parametrize("memory", [8000, 0], ids=["loaded", "by blocks"])
def test_days_have_equal_bits_whatever_the_span_the_blocks_and_the_area(tmp_path, rain, monkeypatch, memory):
    values, parents = rain
    steps = [reduce("mean", "P1D", 0.5)]
    two = read(run(parents[:2], steps, tmp_path / "two.nc", (day(1), day(2))), "rain")
    # Runs of five input slices, which cross the borders of the days.
    monkeypatch.setattr("hydro_fetch.resampling.parents.BLOCK_BYTES", 5 * 16)
    three = read(run(parents, steps, tmp_path / "three.nc", (day(1), day(3)), memory=memory), "rain")
    np.testing.assert_array_equal(two, three[:2])

    cell = product(tmp_path / "cell.nc", "radar", HOURLY[:48], values[:48, :1, :1], "PT1H")
    one = read(run([cell], steps, tmp_path / "one.nc", (day(1), day(2))), "rain")
    np.testing.assert_array_equal(one[:, 0, 0], two[:, 0, 0])


def test_hours_of_many_blocks_are_written_by_blocks_into_zarr(tmp_path, rain):
    _, parents = rain
    out = run(parents, [reduce("sum", "PT15M")], tmp_path / "fine", (day(1), day(3)), format="zarr", memory=0)
    assert read(out, "rain").shape == (288, 2, 2)


def test_a_chain_adds_hours_into_days_from_a_product_already_aggregated(tmp_path, rain):
    _, parents = rain
    days = (day(1), day(3))
    hours = run(parents, [reduce("sum", "PT1H")], tmp_path / "hours.nc", days)
    chained = run([hours], [reduce("sum", "P1D")], tmp_path / "chained.nc", days)
    direct = run(parents, [reduce("sum", "P1D")], tmp_path / "direct.nc", days)
    np.testing.assert_allclose(read(chained, "rain"), read(direct, "rain"), rtol=1e-12)
    np.testing.assert_array_equal(read(chained, "rain_time_share"), read(direct, "rain_time_share"))
    assert field(chained, "quantity_kind")["rain_time_share"] == "none"
    with pytest.raises(OptionRefused, match="accepts no row"):
        run([hours], [reduce("max", "P1D")], tmp_path / "largest.nc", days)
    assert not (tmp_path / "largest.nc").exists()


def test_the_reading_to_the_stamp_takes_the_first_reading_of_the_next_day(tmp_path):
    times = stamps("2026-01-01T00:00", "2026-01-03T00:00", 60)
    values = np.arange(48.0).reshape(48, 1, 1)
    parents = [
        product(
            tmp_path / f"s{n}.nc",
            "sensor",
            times[24 * n : 24 * n + 24],
            values[24 * n : 24 * n + 24],
            "PT1H",
            position="instantaneous",
        )
        for n in range(2)
    ]
    out = run(parents, [reading_of("to_stamp"), reduce("sum", "P1D")], tmp_path / "sum.nc", (day(1), day(1)))
    assert read(out, "spot").ravel().tolist() == [sum(range(1, 25))]
    assert read(out, "spot_time_share").ravel().tolist() == [1]

    readings = run(parents, [reading_of("to_stamp")], tmp_path / "period.nc", (day(1), day(1)))
    assert field(readings, "time_stamp_position") == "interval_end"
    assert field(readings, "retrieved_span")["valid_time"] == ["2026-01-01T01:00:00Z", "2026-01-02T00:00:00Z"]
    np.testing.assert_array_equal(read(readings, "spot").ravel(), np.arange(1.0, 25.0))


def test_a_level_is_not_added_up_by_the_step(tmp_path):
    parent = product(tmp_path / "stage.nc", "gauge", HOURLY[:24], np.ones((24, 1, 1)), "PT1H", position="instantaneous")
    with pytest.raises(OptionRefused, match="accepts no row"):
        run([parent], [reduce("sum", "P1D")], tmp_path / "out.nc", (day(1), day(1)))
    assert not (tmp_path / "out.nc").exists()


def test_a_step_of_another_system_is_refused(tmp_path, rain):
    _, parents = rain
    other = resolve("delivery_missing_inside", "dry")
    with pytest.raises(ResamplingError, match="not a step of resampling"):
        run(parents, [replace(other)], tmp_path / "out.nc", (day(1), day(1)))


def test_the_smallest_share_met_nowhere_writes_nothing(tmp_path, rain):
    _, parents = rain
    with pytest.raises(Exception, match="holds no valid value"):
        run(parents[:1], [reduce("sum", "P1D", 1)], tmp_path / "out.nc", (day(2), day(2)))
    assert not (tmp_path / "out.nc").exists()


def test_the_work_is_done_by_the_registered_function(tmp_path, rain, monkeypatch):
    _, parents = rain
    monkeypatch.setattr(reducers, "total", reducers.mean)
    with pytest.raises(ResamplingError, match="is stated"):
        run(parents, [reduce("sum", "P1D")], tmp_path / "out.nc", (day(1), day(1)))


def test_a_lost_day_with_no_reading_lies_outside_what_the_product_holds(tmp_path):
    times = stamps("2026-01-02T00:00", "2026-01-03T00:00", 60)
    parent = product(tmp_path / "s.nc", "sensor", times, np.ones((24, 1, 1)), "PT1H", position="instantaneous")
    days = (day(1), day(2))
    out = aggregate(
        [parent],
        [reading_of("from_stamp")],
        tmp_path / "period.nc",
        format="netcdf",
        days=days,
        requested_extent=requested(days),
        lost_days={"sensor": ["2026-01-01"]},
        run_context=RUN,
        memory=8000,
    )
    assert field(out, "retrieved_span")["valid_time"] == ["2026-01-02T00:00:00Z", "2026-01-02T23:00:00Z"]
    assert field(out, "lost_days") == []


def test_a_coordinate_without_a_time_axis_is_kept(tmp_path, rain):
    _, parents = rain
    mapped = []
    for number, path in enumerate(parents):
        with open_artifact(path) as data:
            kept = data.load().assign_coords(map_weight=("map_entry", [0.25, 0.75]))
        # Written again by hand, with the record of the parent: a product that holds a map.
        target = tmp_path / f"mapped{number}.nc"
        kept.to_netcdf(target)
        mapped.append(target)
    out = run(mapped, [reduce("sum", "P1D")], tmp_path / "daily.nc", (day(1), day(3)))
    assert read(out, "map_weight").tolist() == [0.25, 0.75]
