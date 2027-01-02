"""Two records of one time."""

import dask.array as da
import numpy as np
import pytest
import xarray as xr

from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.repeats import join
from hydro_fetch.product.options import OptionRefused

TIMES = np.array(["2026-01-01T00", "2026-01-01T00", "2026-01-01T01"], dtype="datetime64[ns]")


def records(second=(1.0, np.nan), flag="a", mark="p", lazy=False):
    values = np.array([[1.0, np.nan], list(second), [3.0, 4.0]], dtype=np.float32)
    if lazy:
        values = da.from_array(values, chunks=(1, 2))
    return xr.Dataset(
        {"number": (("time", "x"), values)},
        coords={
            "time": TIMES,
            "flags": ("time", ["a", flag, "a"]),
            "mark": ("time", ["p", mark, "p"]),
            "source_file": ("time", ["one", "two", "three"]),
        },
    )


@pytest.mark.parametrize("lazy", [False, True])
def test_two_equal_records_give_one(lazy):
    out, step = join(records(lazy=lazy))
    assert (step.decision, step.option) == ("duplicate_records", "refuse")
    assert out["time"].values.tolist() == TIMES[1:].tolist()
    assert out["source_file"].values.tolist() == ["one", "three"]
    np.testing.assert_array_equal(out["number"].values, [[1.0, np.nan], [3.0, 4.0]])


@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize(
    ("change", "differs"),
    [
        ({"second": (2.0, np.nan)}, "number"),
        ({"second": (1.0, 0.0)}, "number"),
        ({"flag": "b"}, "flags"),
        ({"mark": "v"}, "mark"),
    ],
)
def test_records_that_differ_are_refused_by_what_differs(lazy, change, differs):
    with pytest.raises(ProcessingError, match=rf"2026-01-01T00:00:00 \(files one and two\) differ in {differs}"):
        out, _ = join(records(lazy=lazy, **change))
        out["number"].compute()


@pytest.mark.parametrize("option", ["keep_first", "keep_last"])
def test_an_option_not_supported_yet_is_refused(option):
    with pytest.raises(OptionRefused):
        join(records(), option)
