"""Review probes of rainfall in the SWMM form: cases beside those of the chunk's own tests."""

from __future__ import annotations

import pandas as pd
import pytest

from hydro_fetch.delivery import DeliveryError
from hydro_fetch.delivery.deliver import deliver, misfits
from hydro_fetch.product import options

from . import products
from .test_rain_gage import DAY, FORM, applied, assert_applies, delivered, rainfall, request, rows_of


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """Point the option registry at a copy that registers a supported source dataset."""
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def test_one_interval_stamped_at_its_end_runs_without_a_treatment(tmp_path):
    source = rainfall(tmp_path / "source.nc", [25.4], first=f"{DAY} 01:00", time_stamp_position="interval_end")
    run = [f"{DAY} 00:00", f"{DAY} 01:00"]
    file, facts = delivered(tmp_path, source, run_period=run)
    assert rows_of(file) == [("00:00:00", "1.0")]
    assert_applies(applied(file, facts, run), run[0], "1h", [1.0])


def test_interval_end_stamps_on_an_offset_clock_reach_swmm_at_the_local_hours(tmp_path):
    source = rainfall(tmp_path / "source.nc", first=f"{DAY} 06:00", time_stamp_position="interval_end")
    run = [f"{DAY} 00:00", f"{DAY} 03:00"]
    file, facts = delivered(tmp_path, source, clock="-05:00", run_period=run)
    assert rows_of(file) == [("00:00:00", "1.0"), ("01:00:00", "0.0"), ("02:00:00", "2.0")]
    assert_applies(applied(file, facts, run), run[0], "1h", [1.0, 0.0, 2.0])


def test_a_lost_day_closed_by_a_midnight_stamp_stays_with_the_moved_delivery(tmp_path):
    source = rainfall(
        tmp_path / "source.nc",
        [1.0, 2.0],
        first=f"{DAY} 23:00",
        time_stamp_position="interval_end",
        lost_days={"gauge": [DAY]},
    )
    run = [f"{DAY} 22:00", "2024-01-02 00:00"]
    _, facts = delivered(tmp_path, source, run_period=run)
    assert facts["lost_days"] == [{"dataset": "gauge", "day": DAY}]
    assert misfits(source, FORM, tmp_path / "out", request(run_period=run)) == ()


def test_each_feature_keeps_its_own_values_after_the_move(tmp_path):
    source = products.source(
        tmp_path / "source.nc",
        {"rain": [[25.4, 0.0], [0.0, 50.8]]},
        features=("A", "B"),
        times=pd.date_range(f"{DAY} 01:00", periods=2, freq="h"),
        units="mm/h",
        datum=None,
        quantity="rain_rate",
        quantity_kind="rate",
        time_stamp_position="interval_end",
    )
    target = tmp_path / "out"
    run = [f"{DAY} 00:00", f"{DAY} 02:00"]
    deliver(source, FORM, target, request(run_period=run), run_context=products.RUN)
    assert rows_of(target / "rain@A.dat") == [("00:00:00", "1.0"), ("01:00:00", "0.0")]
    assert rows_of(target / "rain@B.dat") == [("00:00:00", "0.0"), ("01:00:00", "2.0")]


def test_hold_inside_the_request_names_the_key_that_carries_it(tmp_path):
    with pytest.raises(DeliveryError, match="^missing_ends: hold does not suit rainfall"):
        deliver(tmp_path / "absent.nc", FORM, tmp_path / "out", request(missing_ends="hold"), run_context=products.RUN)


def test_a_request_without_a_use_does_not_ask_for_a_datum(tmp_path):
    with pytest.raises(DeliveryError) as caught:
        deliver(tmp_path / "absent.nc", FORM, tmp_path / "out", {"units": "in/h"}, run_context=products.RUN)
    assert str(caught.value) == "settings: missing clock, run_period, use"
