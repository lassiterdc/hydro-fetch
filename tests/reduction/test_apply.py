"""A map applied to a block of values: shares, missing values, cut cells and marks."""

from __future__ import annotations

import numpy as np
import pytest

from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import resolve
from hydro_fetch.reduction.apply import ReductionError, apply_map, mark_outputs
from hydro_fetch.reduction.maps import area_mean, one_cell
from tests.reduction.products import GRID, cell_box, features

FLAGS = {"flag_values": np.array([0, 1, 2], dtype="int8"), "flag_meanings": "scaled filled none"}


def applied(made, grid_values, *, time=None, area=None, smallest=0.0, steps=(), marks=None):
    """Apply a map to values given as (time, row, column) of the whole grid."""
    at = made.row * GRID.nx + made.column
    needed, cell = np.unique(at, return_inverse=True)

    def flat(values):
        return None if values is None else np.asarray(values).reshape(len(values), -1)[:, needed]

    return apply_map(
        made,
        cell,
        {"rain": (flat(grid_values), flat(time), flat(area))},
        {name: (flat(values), outputs) for name, (values, outputs) in (marks or {}).items()},
        smallest_share=smallest,
        steps=steps,
    )


def field(*columns: float) -> np.ndarray:
    """One time of the grid that holds these values in the first cells of its first row, else nothing."""
    values = np.full((1, GRID.ny, GRID.nx), np.nan)
    values[0, 0, : len(columns)] = columns
    return values


# Four cells of one row, of equal ground, so each is a quarter of the area.
ROW = features({"basin": cell_box(0, 0, 4, 1)})


@pytest.mark.parametrize(("smallest", "value"), [(0.70, 2.0), (0.80, np.nan), (0.75, 2.0), (0.0, 2.0)])
def test_missing_cells_and_ground_beyond_the_grid_are_alike(smallest: float, value: float):
    missing = applied(area_mean(ROW, GRID), field(1.0, 2.0, 3.0, np.nan), smallest=smallest)
    beyond = applied(
        area_mean(features({"basin": cell_box(-1, 0, 4, 1)}), GRID), field(1.0, 2.0, 3.0), smallest=smallest
    )
    for out in (missing, beyond):
        np.testing.assert_allclose(out["rain"], [[value]], rtol=1e-7)
        np.testing.assert_allclose(out["rain_area_share"], [[0.75]], rtol=1e-7)
        assert out["rain_time_share"].tolist() == [[1.0]]


def test_nothing_measured_is_missing_and_a_dry_feature_is_zero():
    made = area_mean(ROW, GRID)
    nothing = applied(made, field(), smallest=0.0)
    dry = applied(made, field(0.0, 0.0, 0.0, 0.0), smallest=1.0)
    assert np.isnan(nothing["rain"]).all()
    assert (nothing["rain_area_share"].item(), nothing["rain_time_share"].item()) == (0.0, 0.0)
    assert (dry["rain"].item(), dry["rain_area_share"].item()) == (0.0, 1.0)


def test_the_share_of_time_is_weighted_by_the_measured_ground():
    share = field(1.0, 0.5, 1.0, 1.0)
    out = applied(area_mean(ROW, GRID), field(4.0, 4.0, 4.0, np.nan), time=share)
    assert out["rain_time_share"].item() == pytest.approx(2.5 / 3, rel=1e-6)
    assert out["rain"].item() == 4.0


def test_a_cell_covered_in_part_counts_where_it_lies_inside_and_not_where_cut():
    area = field(1.0, 0.5, 1.0, 1.0)
    values = field(1.0, 9.0, 1.0, 1.0)
    inside = applied(area_mean(ROW, GRID), values, area=area)
    assert inside["rain_area_share"].item() == pytest.approx(3.5 / 4, rel=1e-6)
    assert inside["rain"].item() == pytest.approx((3 + 4.5) / 3.5, rel=1e-6)
    # The feature cuts the second cell, so its value may not be divided.
    cut = applied(area_mean(features({"part": cell_box(0, 0, 1.5, 1)}), GRID), values, area=area)
    assert cut["rain_area_share"].item() == pytest.approx(1 / 1.5, rel=1e-6)
    assert cut["rain"].item() == 1.0


def test_a_feature_cut_in_an_hour_with_a_missing_file_keeps_its_share_of_time():
    part = area_mean(features({"part": cell_box(0, 0, 0.5, 1)}), GRID)
    hourly = field(3.0)
    share = field(0.5)
    # Put together in time only: the cell is whole in area, so it may be cut.
    assert applied(part, hourly, time=share)["rain_time_share"].item() == 0.5
    # Put together over an area and covered in part in time: it may not be cut.
    regridded = (MethodStep("spatial_method", "average"),)
    out = applied(part, hourly, time=share, area=field(1.0), steps=regridded)
    assert np.isnan(out["rain"]).all() and out["rain_area_share"].item() == 0.0


def test_one_cell_carries_its_mark_and_share_of_area():
    made = one_cell(features({"gage": cell_box(1, 0).centroid}), GRID)
    out = applied(
        made, field(1.0, 2.0), area=field(1.0, 0.25), smallest=0.2, marks={"how": (field(0, 2), {"how": None})}
    )
    assert (out["rain"].item(), out["rain_area_share"].item(), out["how"].item()) == (2.0, 0.25, 2.0)
    below = applied(made, field(1.0, 2.0), area=field(1.0, 0.25), smallest=0.3)
    assert np.isnan(below["rain"]).all()


def test_marks_of_an_area_mean_are_shares_of_the_measured_ground():
    made = area_mean(ROW, GRID)
    outputs = mark_outputs("how", False, FLAGS, made.marks)
    assert list(outputs) == ["how_scaled_share", "how_filled_share", "how_none_share"]
    wet = mark_outputs("wet", True, {}, made.marks)
    marks = {
        "how": (field(0, 1, 1, 2), outputs),
        "wet": (field(True, True, False, True), wet),
    }
    out = applied(made, field(1.0, 1.0, 1.0, np.nan), marks=marks)
    found = [out[name].item() for name in (*outputs, "wet_share")]
    assert found == pytest.approx([1 / 3, 2 / 3, 0.0, 2 / 3], rel=1e-6)
    assert np.isnan(applied(made, field(), marks=marks)["how_filled_share"]).all()


@pytest.mark.parametrize("attrs", [{}, {"flag_values": [0, 1]}, {"flag_values": [0, 1], "flag_meanings": "one"}])
def test_a_mark_that_does_not_state_its_values_is_refused_by_name(attrs):
    with pytest.raises(ReductionError, match="how"):
        mark_outputs("how", False, attrs, "share")


def test_other_features_blocks_and_cells_change_no_bit():
    rng = np.random.default_rng(3)
    values = rng.random((50, GRID.ny, GRID.nx)) * 100
    values[values < 5] = np.nan
    basin = cell_box(0.3, 0.2, 4.4, 3.9)
    alone = applied(area_mean(features({"a": basin}), GRID), values)
    beside = applied(area_mean(features({"b": cell_box(1, 1, 3, 3), "a": basin}), GRID), values)
    halves = [applied(area_mean(features({"a": basin}), GRID), values[part]) for part in (slice(0, 7), slice(7, 50))]
    for name in alone:
        np.testing.assert_array_equal(alone[name][:, 0], beside[name][:, 1])
        np.testing.assert_array_equal(alone[name], np.concatenate([half[name] for half in halves]))


def test_the_step_takes_the_smallest_share():
    step = resolve("cell_to_feature", "area_mean", {"smallest_share": 0.7, "features_digest": "d"})
    assert step.settings["smallest_share"] == 0.7
