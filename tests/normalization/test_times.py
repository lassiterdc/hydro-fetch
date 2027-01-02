"""The expected stamps, the absent ones and the days accepted as lost."""

from datetime import date

import dask.array as da
import numpy as np
import pytest
import xarray as xr

from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.times import expected, place

DAY = date(2026, 6, 12)
NEXT = date(2026, 6, 13)


def records(times, values=None):
    times = np.asarray(times, dtype="datetime64[ns]")
    values = np.ones((times.size, 2), dtype=np.float32) if values is None else values
    return xr.Dataset(
        {"number": (("time", "x"), values)},
        coords={"time": times, "source_file": ("time", np.array([f"f{i}" for i in range(times.size)]))},
    )


@pytest.mark.parametrize(
    ("timestep", "position", "count", "first", "last"),
    [
        ("PT2M", "instantaneous", 720, "2026-06-12T00:00", "2026-06-12T23:58"),
        ("PT1H", "interval_end", 24, "2026-06-12T01:00", "2026-06-13T00:00"),
    ],
)
def test_expected_stamps_of_a_day(timestep, position, count, first, last):
    stamps = expected((DAY, DAY), timestep, position)
    assert stamps.size == count
    assert (stamps[0], stamps[-1]) == (np.datetime64(first), np.datetime64(last))


def test_one_absent_file_is_missing_and_marked_and_a_missing_field_is_present():
    stamps = expected((DAY, DAY), "PT2M", "instantaneous")
    values = np.ones((719, 2), dtype=np.float32)
    values[3] = np.nan
    given = records(np.delete(stamps, 10), values)
    out = place(given, stamps, "instantaneous", [])
    assert out.sizes["time"] == 720
    assert np.isnan(out["number"][10]).all() and not out["source_has_time"][10]
    assert np.isnan(out["number"][3]).all() and out["source_has_time"][3]


def test_a_stamp_outside_is_left_out_and_one_inside_that_is_not_expected_is_refused():
    stamps = expected((DAY, DAY), "PT1H", "interval_end")
    outside = [np.datetime64("2026-06-12T00:00"), np.datetime64("2026-06-13T01:00")]
    out = place(records([*outside, stamps[0]]), stamps, "interval_end", [])
    assert int(out["source_has_time"].sum()) == 1
    with pytest.raises(ProcessingError, match="f1: the time 2026-06-12T01:30:00"):
        place(records([stamps[0], "2026-06-12T01:30"]), stamps, "interval_end", [])


def test_a_lost_day_is_absent_also_where_a_file_holds_it_and_closes_the_day_before():
    stamps = expected((DAY, NEXT), "PT1H", "interval_end")
    out = place(records(stamps), stamps, "interval_end", [NEXT])
    has = out["source_has_time"].values
    # 00:00 of the lost day ends an interval of the day before.
    assert has[:24].all() and not has[24:].any()
    assert np.isnan(out["number"].values[24:]).all()


def test_placing_reads_no_value():
    def fail():
        raise AssertionError("a value was read")

    lazy = da.from_delayed(__import__("dask").delayed(fail)(), shape=(1, 2), dtype=np.float32)
    stamps = expected((DAY, DAY), "PT1H", "interval_end")
    out = place(records(stamps[:1], lazy), stamps, "interval_end", [])
    assert out.sizes["time"] == 24 and out["number"].chunks is not None
