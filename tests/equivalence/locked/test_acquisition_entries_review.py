"""Reviewer's tests of the acquisition comparisons and of rulings shared between declarations."""

from __future__ import annotations

import datetime as dt
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hydro_fetch.equivalence import decorator, rulings
from hydro_fetch.equivalence import red_on_arrival as red

ROOT = Path(__file__).resolve().parents[3]
HPC = "_old_code_to_refactor/hpc"
LISTING = f"{HPC}/_i_extract_mrms_at_gages.py:39-52"
TIDES = "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:75-122"
DOMAIN = f"{HPC}/_da2_resampling_to_same_tstep.py:208-214"


def _check(output: str, case: str) -> None:
    """Check one ruling from a declaration that supplies only `bounds` on the case `default`."""
    entry = rulings.Ruling("defect", DOMAIN, output, (case,), "corrected", dt.date(2026, 12, 31), "agreed")
    rules = rulings.Rulings(ROOT / "rulings.toml", (entry,))
    declaration = types.SimpleNamespace(item=DOMAIN)
    decorator._check_rulings(ROOT, {}, rules, declaration, ("bounds",), ("default",))


def test_a_ruling_of_another_declaration_of_the_item_is_accepted():
    _check("clipped", "two_shapes_cut")


@pytest.mark.parametrize(
    ("output", "case"),
    [("nothing", "default"), ("nothing", "two_shapes_cut"), ("clipped", "no_such_case"), ("clipped", "two_shapes")],
)
def test_a_ruling_that_no_stored_value_holds_is_refused(output, case):
    """`two_shapes` keeps only the bounds since the cut moved, so a ruling on its grid is stale."""
    with pytest.raises(rulings.RulingError):
        _check(output, case)


def test_the_listing_entry_keeps_to_the_year_and_leaves_out_the_quality_file(tmp_path):
    for name in ("2015_mrms_a.zarr", "2015_mrms_qaqc.zarr", "2016_mrms_a.zarr"):
        (tmp_path / name).mkdir()

    found = red.new_side(LISTING, ROOT)({"fldr_mrms": str(tmp_path), "year": "2015"})

    assert list(found["files"]) == ["2015_mrms_a.zarr"]


class _Station:
    """A tide service with one reading of each product on the last day asked about."""

    def __init__(self, station):
        pass

    def get_data(self, *, begin_date, end_date, product):
        stamps = pd.DatetimeIndex([pd.Timestamp("1927-07-02 00:00")])
        inside = (stamps >= pd.Timestamp(begin_date)) & (stamps < pd.Timestamp(end_date) + pd.Timedelta("1D"))
        return pd.DataFrame({"v": np.full(int(inside.sum()), 1.5)}, index=stamps[inside])


def test_a_failed_tide_product_is_named_and_the_others_keep_their_values(tmp_path):
    stand_ins = types.SimpleNamespace(
        tide=types.SimpleNamespace(module=lambda: types.SimpleNamespace(Station=_Station)),
        clock=types.SimpleNamespace(day=dt.date(1927, 7, 3)),
    )
    inputs = {"si": stand_ins, "folder": tmp_path, "fail": ["predictions"]}

    found = red.new_side(TIDES, ROOT)(inputs)

    assert str(found["errors"]) == "predictions failed to download. Error: stand-in refused predictions"
    assert list(found["counts"]) == [1, 0, 1, 0]
    assert [line.split("|")[1] for line in str(found["requests"]).split("\n")] == [
        "water_level",
        "predictions",
        "hourly_height",
    ]
