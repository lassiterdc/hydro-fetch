"""A second product's time axis and grid: the operation, its shares and the steps handed back."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
import pytest

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import resolve
from hydro_fetch.resampling.align import Axis, align
from hydro_fetch.resampling.share import ResamplingError
from tests.query.test_after_alignment import PAIRS
from tests.resampling.products import reduce, sampled, stamps

START = "2026-01-01T00:00"
GRID = Grid("EPSG:4326", (0.0, 4.0), (0.0, 4.0), 4, 4)
COARSE = Grid("EPSG:4326", (0.0, 4.0), (0.0, 4.0), 2, 2)


def every(minutes: int, count: int, start: str = START) -> np.ndarray:
    return stamps(start, str(np.datetime64(start) + np.timedelta64(minutes * count, "m")), minutes)


def axis(times: np.ndarray, step: str, position: str = "interval_start", grid: Grid | None = None) -> Axis:
    return Axis(grid, times, step, position)


def run(given: Any, onto: Axis, **choice: Any):
    out = align(given, onto, **choice)
    return out, out.values.values, None if out.time_share is None else out.time_share.values


def test_a_rate_reduced_over_two_minute_periods_counts_their_overlap():
    onto = axis(every(5, 1), "PT5M")
    given = sampled([1.0, 2.0, 3.0], every(2, 3), "PT2M")
    _, values, share = run(given, onto, reducer=reduce("mean", "PT5M"))
    assert values.tolist() == [pytest.approx(9 / 5)] and share.tolist() == [1.0]

    gap = sampled([1.0, np.nan, 3.0], every(2, 3), "PT2M")
    _, values, share = run(gap, onto, reducer=reduce("mean", "PT5M"))
    assert values.tolist() == [pytest.approx(5 / 3)] and share.tolist() == [pytest.approx(3 / 5)]


def test_several_periods_need_a_reducer_and_the_refusal_names_both_steps():
    given = sampled([1.0, 2.0], every(2, 2), "PT2M")
    with pytest.raises(ResamplingError, match="PT5M.*PT2M"):
        align(given, axis(every(5, 1), "PT5M"), smallest_share=0.5)


def test_the_smallest_share_is_stated_once():
    given = sampled([1.0], every(60, 1), "PT1H")
    onto = axis(every(2, 30), "PT2M")
    with pytest.raises(ResamplingError, match="smallest share"):
        align(given, onto)
    with pytest.raises(ResamplingError, match="second one"):
        align(given, onto, reducer=reduce("mean", "PT2M"), smallest_share=0.5)


def test_a_wanted_period_holds_the_value_of_its_hour_and_is_missing_elsewhere():
    # Hours 1 and 3 are held; hour 2 is a gap, and hours 0 and 4 lie before and after.
    given = sampled([4.0, 8.0], every(60, 5)[[1, 3]], "PT1H")
    out, values, share = run(given, axis(every(30, 10), "PT30M"), smallest_share=0.0)

    expected = [np.nan, np.nan, 4, 4, np.nan, np.nan, 8, 8, np.nan, np.nan]
    np.testing.assert_array_equal(values, expected)
    assert share.tolist() == [0, 0, 1, 1, 0, 0, 1, 1, 0, 0]
    (step,) = out.steps
    assert (step.decision, step.option, dict(step.settings)) == (
        "time_axis",
        "within_period",
        {"timestep": "PT30M", "smallest_share": 0.0},
    )


def test_an_amount_is_divided_where_it_is_cut_and_not_when_part_of_it_was_measured():
    given = sampled([6.0, 6.0], every(60, 2), "PT1H", kind="amount", time_share=[1.0, 0.75])
    _, values, _ = run(given, axis(every(30, 4), "PT30M"), smallest_share=0.0)
    np.testing.assert_array_equal(values, [3, 3, np.nan, np.nan])


@pytest.mark.parametrize(("smallest", "kept"), [(0.7, True), (0.8, False)])
def test_a_period_wanted_as_it_is_passes_by_its_share(smallest, kept):
    given = sampled([2.0], every(60, 1), "PT1H", time_share=[0.75])
    out, values, share = run(given, axis(every(60, 1), "PT1H"), smallest_share=smallest)
    assert share.tolist() == [0.75]
    assert np.isfinite(values[0]) == kept
    assert out.steps[-1].settings["smallest_share"] == smallest


def test_a_reducer_that_is_not_applied_records_within_period_with_its_share():
    given = sampled([2.0], every(60, 1), "PT1H")
    out, values, _ = run(given, axis(every(30, 2), "PT30M"), reducer=reduce("mean", "PT30M", 0.4))
    assert values.tolist() == [2.0, 2.0]
    assert [(step.option, step.settings["smallest_share"]) for step in out.steps] == [("within_period", 0.4)]


@pytest.mark.parametrize("cut", [1, 3])
def test_two_from_five_minutes_gets_one_answer_for_a_cut_and_a_wide_request(cut):
    # A cut that touches one input period only, and a request with a file missing.
    times = every(5, 6)[:cut] if cut == 1 else every(5, 6)[[0, 2, 3]]
    given = sampled([12.0] * len(times), times, "PT5M", kind="amount")
    onto = axis(every(2, 2), "PT2M")
    with pytest.raises(ResamplingError, match="reducer"):
        align(given, onto, smallest_share=0.0)
    out, _, _ = run(given, onto, reducer=reduce("sum", "PT2M"))
    assert (out.kind, out.unit) == ("amount", "mm")
    with pytest.raises(ResamplingError, match="two kinds"):
        align(given, onto, reducer=reduce("mean", "PT2M"))


def test_months_and_days_of_any_span_get_the_same_refusal():
    for count in (1, 40):
        given = sampled([1.0] * count, every(1440, count), "P1D", kind="amount")
        with pytest.raises(ResamplingError, match="reducer is needed"):
            align(given, axis(np.array([START], dtype="datetime64[ns]"), "P1M"), smallest_share=0.0)


def instants(step: int, count: int, kind: str = "level"):
    name = {6: "PT6M", 60: "PT1H", 1440: "P1D"}[step]
    return sampled(np.arange(count, dtype="float64"), every(step, count), name, kind=kind, position="instantaneous")


def test_readings_are_taken_at_the_wanted_instants():
    given = instants(6, 20)
    times = np.array([f"2026-01-01T{at}" for at in ("00:00", "01:00", "03:00")], dtype="datetime64[ns]")
    out, values, share = run(given, axis(times, "PT1H", "instantaneous"), smallest_share=0.0)
    np.testing.assert_array_equal(values, [0, 10, np.nan])
    assert share.tolist() == [1, 1, 0]
    assert (out.position, out.steps[-1].option) == ("instantaneous", "within_period")


def test_readings_reach_only_longer_periods_through_a_reducer():
    day = axis(every(1440, 1), "P1D")
    out, values, _ = run(instants(6, 240), day, reducer=reduce("mean", "P1D"))
    assert values.tolist() == [pytest.approx(119.5)] and out.position == "interval_start"
    with pytest.raises(ResamplingError, match="reducer"):
        align(instants(6, 240), day, smallest_share=0.0)
    for times, step in ((every(6, 10), "PT6M"), (every(60, 1), "PT1H")):
        with pytest.raises(ResamplingError, match="instant"):
            align(instants(60, 3), axis(times, step), reducer=reduce("mean", step))


@pytest.mark.parametrize("position", ["interval_start", "interval_end"])
def test_a_reducer_that_gives_readings_is_refused_onto_periods(position):
    with pytest.raises(ResamplingError, match="readings at instants"):
        align(
            instants(6, 30),
            axis(every(60, 2, "2026-01-01T01:00"), "PT1H", position),
            reducer=reduce("instantaneous", "PT1H"),
        )


def test_periods_are_refused_beside_instants():
    given = sampled([1.0], every(60, 1), "PT1H", kind="level")
    with pytest.raises(ResamplingError, match="instant"):
        align(given, axis(every(60, 1), "PT1H", "instantaneous"), smallest_share=0.0)


def gridded(values: np.ndarray, times: np.ndarray, step: str, **facts: Any):
    given = sampled(values, times, step, **facts)
    coords = {"y": [3.5, 2.5, 1.5, 0.5], "x": [0.5, 1.5, 2.5, 3.5]}
    share = None if given.time_share is None else given.time_share.assign_coords(coords)
    return type(given)(
        given.values.assign_coords(coords), share, None, given.kind, given.unit, step, given.position, grid=GRID
    )


def average(share: float = 0.0):
    return resolve("spatial_method", "average", {"smallest_share": share})


def test_longer_periods_are_made_before_the_grid_and_shorter_ones_after_it():
    given = gridded(np.full((4, 4, 4), 2.0), every(30, 4), "PT30M")
    longer = align(given, axis(every(60, 2), "PT1H", grid=COARSE), method=average(), reducer=reduce("sum", "PT1H"))
    assert [step.option for step in longer.steps] == ["sum", "average"]
    assert longer.values.shape == (2, 2, 2) and longer.grid == COARSE
    np.testing.assert_allclose(longer.values.values, 2.0)
    shorter = align(given, axis(every(10, 12), "PT10M", grid=COARSE), method=average(), smallest_share=0.0)
    assert [step.option for step in shorter.steps] == ["average", "within_period"]
    np.testing.assert_allclose(shorter.values.values, 2.0)


def test_an_hour_with_a_missing_file_keeps_its_share_of_time_on_the_other_grid():
    share = np.full((1, 4, 4), 0.5)
    given = gridded(np.full((1, 4, 4), 3.0), every(60, 1), "PT1H", time_share=share)
    out = align(given, axis(every(60, 1), "PT1H", grid=COARSE), method=average(), smallest_share=0.5)
    np.testing.assert_allclose(out.time_share.values, 0.5)
    np.testing.assert_allclose(out.values.values, 3.0)
    np.testing.assert_allclose(out.area_share.values, 1.0)


def test_without_a_method_the_grid_stays_and_another_grid_is_refused():
    given = gridded(np.ones((1, 4, 4)), every(60, 1), "PT1H")
    out = align(given, axis(every(30, 2), "PT30M", grid=GRID), smallest_share=0.0)
    assert out.values.shape == (2, 4, 4) and out.grid == GRID
    with pytest.raises(ResamplingError, match="spatial method"):
        align(given, axis(every(30, 2), "PT30M", grid=COARSE), smallest_share=0.0)


def test_nothing_is_computed_or_written_by_the_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    given = gridded(np.ones((1, 4, 4)), every(60, 1), "PT1H")
    out = align(given, axis(every(60, 1), "PT1H", grid=COARSE), method=average(), smallest_share=0.0)
    assert out.values.chunks is not None and out.area_share.chunks is not None
    assert list(tmp_path.iterdir()) == []


# The pairs of `query`: "kind" refusals come from comparing two products, which align does not do.
# Periods of a day from noon lie off the declared time step, so align refuses the stamps.
@pytest.mark.parametrize("row", [name for name in PAIRS if name != "days-from-noon"])
def test_each_pair_of_the_table_of_query_gets_the_same_answer(row):
    (kind, step), (other_kind, other_step), option, expected = PAIRS[row]
    steps = {"PT1H": 60, "P1D": 1440, "PT3M": 3, "PT2M": 2}
    first = every(steps[step], 2880 // steps[step])
    onto = axis(every(steps[other_step], 2880 // steps[other_step]), other_step)
    given = sampled(np.ones(len(first)), first, step, kind=kind)
    reducer = reduce(option, other_step)
    if expected in ("held", "two kinds, rate and amount"):
        with pytest.raises(ResamplingError, match=expected):
            align(given, onto, reducer=reducer)
        return
    out = align(given, onto, reducer=reducer)
    if expected == "kind":
        assert out.kind != other_kind
        return
    assert (out.kind, out.unit) == expected[:2]
    assert (out.steps[-1].decision == "temporal_reducer") is expected[2]
    assert datetime(2026, 1, 1) == out.values["time"].values[0].astype("datetime64[us]").item()


def test_a_monthly_input_counts_the_days_of_its_own_month():
    months = np.array(["2026-01-01", "2026-02-01"], dtype="datetime64[ns]")
    given = sampled([31.0, 56.0], months, "P1M", kind="amount")
    _, values, _ = run(given, axis(every(1440, 2, "2026-01-31T00:00"), "P1D"), smallest_share=0.0)
    np.testing.assert_allclose(values, [1.0, 2.0])

    year = axis(months[:1], "P1Y")
    out, values, share = run(given, year, reducer=reduce("sum", "P1Y"))
    assert values.tolist() == [87.0] and share.tolist() == [pytest.approx(59 / 365)]
