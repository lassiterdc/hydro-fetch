"""Joining the pieces of one series."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product.series import SeriesError, join_in_time


def piece(day, *, latitude=(30.0, 31.0), label=None):
    """One day of rain: two instants on a grid of two latitudes, with one reading missing."""
    times = np.array([f"2024-01-0{day}T00:00", f"2024-01-0{day}T12:00"], dtype="datetime64[ns]")
    data = xr.Dataset(
        {"rain": (("time", "latitude"), np.array([[day, np.nan], [day + 0.5, day]]), {"units": "mm"})},
        coords={"time": times, "latitude": list(latitude)},
        attrs={"source": "made-up", "file": f"day{day}"},
    )
    return data if label is None else data.expand_dims(kind=[label])


def test_three_days_in_order_give_one_series_with_values_and_gaps_unchanged():
    pieces = [piece(day).assign_coords(hf_record=f"record {day}") for day in (1, 2, 3)]

    joined = join_in_time(pieces)

    np.testing.assert_array_equal(joined["time"].values, np.concatenate([p["time"].values for p in pieces]))
    np.testing.assert_array_equal(joined["rain"].values, np.concatenate([p["rain"].values for p in pieces]))
    assert joined["rain"].attrs == {"units": "mm"}
    assert joined.attrs == {"source": "made-up"}
    assert "hf_record" not in joined.variables


@pytest.mark.parametrize("days", [(1, 1), (2, 1)], ids=["twice", "out-of-order"])
def test_times_that_repeat_or_go_back_are_refused(days):
    with pytest.raises(SeriesError, match="repeat or go back"):
        join_in_time([piece(day) for day in days])


def test_grids_that_differ_are_refused_by_the_name_of_the_coordinate():
    with pytest.raises(SeriesError, match="'latitude'"):
        join_in_time([piece(1), piece(2, latitude=(30.0, 31.5))])


def test_labels_of_a_named_axis_are_united_with_gaps_where_a_piece_has_none():
    first, second = piece(1, label="raw"), piece(2, label="corrected")

    joined = join_in_time([first, second], labels=("kind",))

    assert joined["kind"].values.tolist() == ["corrected", "raw"]
    raw = joined["rain"].sel(kind="raw").values
    corrected = joined["rain"].sel(kind="corrected").values
    np.testing.assert_array_equal(raw[:2], first["rain"].values[0])
    np.testing.assert_array_equal(corrected[2:], second["rain"].values[0])
    assert np.isnan(raw[2:]).all() and np.isnan(corrected[:2]).all()


def test_labels_that_differ_on_an_axis_not_named_are_refused():
    with pytest.raises(SeriesError, match="'kind'"):
        join_in_time([piece(1, label="raw"), piece(2, label="corrected")])


def test_a_written_series_keeps_the_values_whatever_the_first_piece_was_stored_as(tmp_path):
    """Packing and integer types of one stored piece must not reach the joined values."""
    pieces = []
    for day, kind, values, packing in (
        (1, "raw", [1.0, 2.0], {"dtype": "int16", "scale_factor": 0.5, "_FillValue": -9999}),
        (2, "raw", [0.1, 30000.0], {}),
        (3, "corrected", [3.0, 4.0], {}),
    ):
        times = np.array([f"2024-01-0{day}T00:00", f"2024-01-0{day}T12:00"], dtype="datetime64[ns]")
        data = xr.Dataset({"rain": ("time", np.array(values))}, coords={"time": times}).expand_dims(kind=[kind])
        data["rain"].encoding = packing
        data.to_netcdf(tmp_path / f"{day}.nc")
        pieces.append(xr.load_dataset(tmp_path / f"{day}.nc"))

    join_in_time(pieces, labels=("kind",)).to_netcdf(tmp_path / "joined.nc")

    written = xr.load_dataset(tmp_path / "joined.nc")
    gap = np.nan
    np.testing.assert_array_equal(written["rain"].sel(kind="raw").values, [1, 2, 0.1, 30000, gap, gap])
    np.testing.assert_array_equal(written["rain"].sel(kind="corrected").values, [gap] * 4 + [3, 4])


def test_no_piece_is_refused():
    with pytest.raises(SeriesError, match="no piece"):
        join_in_time([])


def test_pieces_in_different_units_are_refused():
    other = piece(2)
    other["rain"].attrs["units"] = "in"
    with pytest.raises(SeriesError, match="units"):
        join_in_time([piece(1), other])
