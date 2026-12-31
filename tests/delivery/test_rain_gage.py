"""Tests of rainfall in the SWMM form: the rate SWMM applies, the refusals and the gage settings."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery import DeliveryError, header, swmm_series
from hydro_fetch.delivery.deliver import deliver, misfits
from hydro_fetch.product import options
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

from . import products, swmm_model

FORM = "swmm_time_series"
DAY = "2024-01-01"
RUN = [f"{DAY} 00:00", f"{DAY} 03:00"]
RATES = [25.4, 0.0, 50.8]
FLOW_UNITS = {"in/h": "CFS", "mm/h": "CMS", "in": "CFS", "mm": "CMS"}


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """Point the option registry at a copy that registers a supported source dataset."""
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def rainfall(path, values=RATES, *, first=f"{DAY} 00:00", freq="h", **facts):
    """Emit a rainfall product, by default a rate stamped at the start of each hour."""
    given = {
        "units": "mm/h",
        "datum": None,
        "quantity": "rain_rate",
        "quantity_kind": "rate",
        "time_stamp_position": "interval_start",
        **facts,
    }
    rows = values if isinstance(values, dict) else {"rain": values}
    count = len(next(iter(rows.values())))
    return products.source(path, rows, times=pd.date_range(first, periods=count, freq=freq), **given)


def request(**overrides):
    """Return a valid SWMM rainfall request with `overrides` applied."""
    return {"units": "in/h", "clock": "UTC", "run_period": RUN, "use": "rainfall", **overrides}


def delivered(tmp_path, source, **overrides):
    """Deliver `source` and return the one file and the facts of its header."""
    target = tmp_path / "out"
    deliver(source, FORM, target, request(**overrides), run_context=products.RUN)
    file = target / "rain@A.dat"
    return file, header.parse(file.read_text(encoding="utf-8"))


def rows_of(file):
    """Return the data rows of one delivered file, without the date."""
    lines = file.read_text(encoding="utf-8").splitlines()
    return [tuple(line.split("\t")[1:]) for line in lines if not line.startswith(";")]


def applied(file, facts, run=RUN, **options_of_run):
    """Return the rate SWMM applies at each report period, with the gage set as the header says."""
    gage = facts["SWMM rain gage"]
    start, end = (pd.Timestamp(text).to_pydatetime() for text in run)
    report = swmm_model.rain(
        file,
        start,
        end,
        units=FLOW_UNITS[facts["units"]],
        rainfall_type=gage["rainfall type"],
        interval=gage["recording interval"],
        **options_of_run,
    )
    return {pd.Timestamp(stamp): value for stamp, value in report}


def assert_applies(found, first, step, rates):
    """Assert that every report period inside an interval has the rate of that interval."""
    begin, length = pd.Timestamp(first), pd.Timedelta(step)
    inside = {stamp: value for stamp, value in found.items() if begin <= stamp < begin + len(rates) * length}
    assert len(inside) >= len(rates)
    for stamp, value in inside.items():
        assert value == pytest.approx(rates[int((stamp - begin) // length)]), stamp


@pytest.mark.parametrize(("position", "first"), [("interval_start", f"{DAY} 00:00"), ("interval_end", f"{DAY} 01:00")])
def test_swmm_applies_the_rate_over_its_interval(tmp_path, position, first):
    source = rainfall(tmp_path / "source.nc", first=first, time_stamp_position=position)
    file, facts = delivered(tmp_path, source)
    assert rows_of(file) == [("00:00:00", "1.0"), ("01:00:00", "0.0"), ("02:00:00", "2.0")]
    assert facts["time_stamp_position"] == "interval_start"
    assert_applies(applied(file, facts), f"{DAY} 00:00", "1h", [1.0, 0.0, 2.0])


@pytest.mark.parametrize(
    ("kind", "stated", "units", "rates"),
    [
        ("rate", "mm/h", "mm/h", [25.4, 0.0, 50.8]),
        ("amount", "mm", "mm", [50.8, 0.0, 101.6]),
        ("amount", "mm", "in", [2.0, 0.0, 4.0]),
    ],
)
def test_swmm_applies_an_amount_as_a_volume_and_both_unit_systems(tmp_path, kind, stated, units, rates):
    """An amount in half an hour is twice that number as a rate."""
    source = rainfall(
        tmp_path / "source.nc",
        freq="30min",
        timestep="PT30M",
        units=stated,
        quantity="rain" if kind == "amount" else "rain_rate",
        quantity_kind=kind,
    )
    run = [f"{DAY} 00:00", f"{DAY} 01:30"]
    file, facts = delivered(tmp_path, source, units=units, run_period=run)
    assert facts["SWMM rain gage"] == {
        "data source": "TIMESERIES",
        "rainfall type": "VOLUME" if kind == "amount" else "INTENSITY",
        "recording interval": "0:30",
        "unit system": "US, flow units CFS, GPM or MGD" if units == "in" else "SI, flow units CMS, LPS or MLD",
    }
    assert_applies(applied(file, facts, run, report_step="00:05:00"), run[0], "30min", rates)


@pytest.mark.parametrize(
    ("timestep", "interval", "report_step"),
    [("PT2M", "0:02", "00:01:00"), ("PT90S", "0:01:30", "00:00:30"), ("P1D", "24:00", "06:00:00")],
)
def test_the_stated_recording_interval_is_one_swmm_reads(tmp_path, timestep, interval, report_step):
    step = pd.Timedelta(timestep)
    source = rainfall(tmp_path / "source.nc", freq=step, timestep=timestep)
    run = [f"{DAY} 00:00", str(pd.Timestamp(DAY) + 3 * step)]
    file, facts = delivered(tmp_path, source, run_period=run)
    assert facts["SWMM rain gage"]["recording interval"] == interval
    assert_applies(applied(file, facts, run, report_step=report_step), run[0], step, [1.0, 0.0, 2.0])


@pytest.mark.parametrize(("timestep", "seconds"), [("PT1M", 60), ("PT90S", 90), ("PT2M", 120)])
def test_a_rate_begins_at_most_one_second_early(tmp_path, timestep, seconds):
    """SWMM looks one second ahead, seen when it reports every second."""
    source = rainfall(tmp_path / "source.nc", [25.4, 50.8, 76.2, 0.0], freq=f"{seconds}s", timestep=timestep)
    start = pd.Timestamp(DAY)
    run = [str(start), str(start + pd.Timedelta(seconds=4 * seconds))]
    file, facts = delivered(tmp_path, source, run_period=run)
    found = applied(file, facts, run, report_step="00:00:01")
    rates = [1.0, 2.0, 3.0, 0.0, 0.0]
    second = pd.Timedelta(seconds=1)
    assert len(found) == 4 * seconds
    for stamp, value in found.items():
        assert value == pytest.approx(rates[(stamp + second - start) // second // seconds]), stamp


@pytest.mark.parametrize("report_step", ["00:00:01", "00:00:30"])
@pytest.mark.parametrize("wet", [0, 1, 2])
def test_swmm_applies_the_depth_of_each_interval_but_for_a_second_at_the_ends_of_the_run(tmp_path, wet, report_step):
    """One wet minute of 1 inch per second: at the start of the run, inside it and at its end."""
    values = [0.0, 0.0, 0.0]
    values[wet] = 3600 * 25.4
    file, facts = delivered(
        tmp_path,
        rainfall(tmp_path / "source.nc", values, freq="60s", timestep="PT1M"),
        run_period=[f"{DAY} 00:00", f"{DAY} 00:03"],
    )
    gage = facts["SWMM rain gage"]
    start = pd.Timestamp(DAY).to_pydatetime()
    depth = swmm_model.rain_depth(
        file,
        start,
        start + pd.Timedelta(minutes=3).to_pytimedelta(),
        units="CFS",
        rainfall_type=gage["rainfall type"],
        interval=gage["recording interval"],
        report_step=report_step,
    )
    if wet == 1:
        assert depth == pytest.approx(60.0, abs=0.01)
    else:
        assert 58.99 <= depth <= 60.01
    if wet == 0 and report_step == "00:00:01":
        assert depth == pytest.approx(59.0, abs=0.01)


@pytest.mark.parametrize("timestep", ["PT1S", "PT30S", "PT90.5S"])
def test_an_interval_swmm_cannot_time_is_refused(tmp_path, timestep):
    source = rainfall(tmp_path / "source.nc", freq=pd.Timedelta(timestep), timestep=timestep)
    with pytest.raises(DeliveryError, match="at least one minute"):
        deliver(source, FORM, tmp_path / "out", request(), run_context=products.RUN)
    assert not (tmp_path / "out").exists()


def test_an_all_dry_series_has_a_zero_row_for_each_step_and_runs(tmp_path):
    file, facts = delivered(tmp_path, rainfall(tmp_path / "source.nc", [0.0, 0.0, 0.0]))
    assert rows_of(file) == [("00:00:00", "0.0"), ("01:00:00", "0.0"), ("02:00:00", "0.0")]
    assert set(applied(file, facts).values()) == {0.0}


def test_the_moved_stamps_are_recorded_with_the_spans_and_the_lost_days(tmp_path):
    source = rainfall(
        tmp_path / "source.nc",
        [1.0] * 24,
        first=f"{DAY} 01:00",
        time_stamp_position="interval_end",
        lost_days={"gauge": [DAY]},
    )
    target = tmp_path / "out"
    wanted = request(run_period=[f"{DAY} 00:00", "2024-01-02 00:00"])
    deliver(source, FORM, target, wanted, run_context=products.RUN)
    text = Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    root = next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)
    steps = json.loads(root["step_list"])
    assert [step["decision"] for step in steps] == [
        "delivery_form",
        "delivery_stamps",
        "delivery_units",
        "delivery_clock",
    ]
    assert steps[1]["settings"] == {"timestep": "P0DT1H0M0S", "from": "interval_end", "to": "interval_start"}
    assert json.loads(root["time_stamp_position"]) == "interval_start"
    span = {"valid_time": [f"{DAY}T00:00:00Z", f"{DAY}T23:00:00Z"]}
    assert json.loads(root["requested_span"]) == span
    assert json.loads(root["retrieved_span"]) == span
    assert json.loads(root["lost_days"]) == [{"dataset": "gauge", "day": DAY}]
    assert list(swmm_series.read(target).indexes["time"]) == list(pd.date_range(DAY, periods=24, freq="h"))
    assert misfits(source, FORM, target, wanted) == ()


def test_a_product_stamped_at_the_start_records_no_move(tmp_path):
    _, facts = delivered(tmp_path, rainfall(tmp_path / "source.nc"))
    assert [step["decision"] for step in facts["step_list"]] == ["delivery_form", "delivery_units", "delivery_clock"]


def test_the_last_row_covers_its_interval_and_a_longer_run_needs_a_treatment(tmp_path):
    source = rainfall(tmp_path / "source.nc")
    target = tmp_path / "out"
    longer = [f"{DAY} 00:00", f"{DAY} 03:01"]
    with pytest.raises(DeliveryError, match=r"missing at the ends at \[\['2024-01-01T03:00:00Z'.*set missing_ends"):
        deliver(source, FORM, target, request(run_period=longer), run_context=products.RUN)
    assert not target.exists()


def test_a_run_that_starts_and_ends_inside_an_interval_gets_rows_on_the_time_step(tmp_path):
    run = ["2023-12-31 22:30", f"{DAY} 04:30"]
    file, facts = delivered(tmp_path, rainfall(tmp_path / "source.nc"), run_period=run, missing_ends="dry")
    assert rows_of(file) == [
        ("22:00:00", "0.0"),
        ("23:00:00", "0.0"),
        ("00:00:00", "1.0"),
        ("01:00:00", "0.0"),
        ("02:00:00", "2.0"),
        ("03:00:00", "0.0"),
        ("04:00:00", "0.0"),
    ]
    treated = next(step for step in facts["step_list"] if step["decision"] == "delivery_missing_ends")
    assert treated["settings"]["times"] == {
        "rain": {
            "A": [["2023-12-31T22:00:00Z", "2023-12-31T23:00:00Z"], [f"{DAY}T03:00:00Z", f"{DAY}T04:00:00Z"]],
        }
    }
    found = applied(file, facts, run)
    assert_applies(found, f"{DAY} 00:00", "1h", [1.0, 0.0, 2.0])
    assert {
        value for stamp, value in found.items() if not pd.Timestamp(DAY) <= stamp < pd.Timestamp(f"{DAY} 03:00")
    } == {0.0}


@pytest.mark.parametrize(("treatment", "row"), [("dry", "0.0"), ("interpolate", "2.0")])
def test_a_missing_reading_stops_the_delivery_until_a_treatment_is_chosen(tmp_path, treatment, row):
    source = rainfall(tmp_path / "source.nc", [1.0, np.nan, 3.0])
    with pytest.raises(DeliveryError, match="set missing_inside"):
        deliver(source, FORM, tmp_path / "out", request(units="mm/h"), run_context=products.RUN)
    file, _ = delivered(tmp_path, source, units="mm/h", missing_inside=treatment)
    assert rows_of(file)[1] == ("01:00:00", row)


@pytest.mark.parametrize(
    ("facts", "word"),
    [
        ({"time_stamp_position": "instantaneous", "quantity": "rain_moment"}, "instantaneous"),
        ({"quantity_kind": "level", "quantity": "water_level", "units": "m"}, "level"),
        ({"values": [1.0, -3.0, 0.0]}, r"feature 'A': -3.0 at 2024-01-01T01:00:00Z"),
        ({"values": [1.0, np.inf, 0.0]}, "infinite"),
    ],
)
def test_a_product_a_rain_gage_would_apply_wrongly_is_refused(tmp_path, facts, word):
    source = rainfall(tmp_path / "source.nc", **facts)
    with pytest.raises(DeliveryError, match=word):
        deliver(source, FORM, tmp_path / "out", request(), run_context=products.RUN)
    assert not (tmp_path / "out").exists()


def test_variables_with_different_stamp_positions_are_refused(tmp_path):
    source = rainfall(
        tmp_path / "source.nc",
        {"rain": RATES, "other": RATES},
        time_stamp_position={"rain": "interval_start", "other": "interval_end"},
    )
    with pytest.raises(DeliveryError, match="share one time axis"):
        deliver(source, FORM, tmp_path / "out", request(), run_context=products.RUN)


def test_a_record_that_states_no_position_is_refused():
    data = xr.Dataset(
        {"rain": (("time", "feature"), [[1.0]])}, coords={"time": pd.DatetimeIndex([DAY]), "feature": ["A"]}
    )
    with pytest.raises(DeliveryError, match="time_stamp_position is None"):
        swmm_series.FORMS[FORM].uses["rainfall"].check(data, {"quantity_kind": "rate", "timestep": "PT1H"}, request())


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"units": "mm"}, "mm"),
        ({"units": "m/s"}, "in/h or mm/h"),
        ({"missing_ends": "hold"}, "hold"),
        ({"vertical_datum": "NAVD88"}, "unknown vertical_datum"),
        ({"use": "snowfall"}, "water_level, rainfall"),
        ({"use": "water_level", "vertical_datum": "NAVD88", "units": "m"}, "a water level is a level"),
    ],
)
def test_a_request_that_does_not_suit_rainfall_is_refused(tmp_path, change, word):
    source = rainfall(tmp_path / "source.nc")
    with pytest.raises(DeliveryError, match=word):
        deliver(source, FORM, tmp_path / "out", request(**change), run_context=products.RUN)
    assert not (tmp_path / "out").exists()
