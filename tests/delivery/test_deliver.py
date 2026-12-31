"""Tests of the delivery entry point: its refusals, the record it writes and SWMM reading the file."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hydro_fetch.delivery import DeliveryError, header, swmm_series
from hydro_fetch.delivery.deliver import deliver, load
from hydro_fetch.product import options
from hydro_fetch.product.container import payload_digest
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

from . import products, swmm_model

BASE = {
    "units": "m",
    "clock": "UTC",
    "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"],
    "use": "water_level",
    "vertical_datum": "NAVD88",
}
REQUIRED = ("units", "clock", "run_period", "use", "vertical_datum")
SPAN = ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]
HOURLY = pd.date_range("2024-01-01 00:00", periods=3, freq="h")


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """Point the option registry at a copy that registers a supported source dataset."""
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def settings(**overrides):
    """Return a valid SWMM water level request with `overrides` applied; `...` removes a key."""
    out = dict(BASE)
    for key, value in overrides.items():
        if value is ...:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def root(target):
    """Return the root entity of the delivered artifact's sidecar record."""
    text = Path(str(target) + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    return next(entity for entity in json.loads(text)["@graph"] if entity["@id"] == ROOT_ID)


def field(target, name):
    """Return the decoded record field `name` of the delivered artifact."""
    return json.loads(root(target)[name])


def steps(target):
    """Return the recorded steps of the delivered artifact in order."""
    return field(target, "step_list")


def header_facts(target, variable="water", feature="A"):
    """Return the facts parsed from the header of one delivered SWMM file."""
    text = (Path(target) / f"{variable}@{feature}.dat").read_text(encoding="utf-8")
    return header.parse(text.splitlines())


def rows_of(target, variable="water", feature="A"):
    """Return the data rows of one delivered SWMM file."""
    text = (Path(target) / f"{variable}@{feature}.dat").read_text(encoding="utf-8")
    return [line.split("\t") for line in text.splitlines() if not line.startswith(";")]


def test_deliver_writes_the_swmm_directory_and_record(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    result = deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert result == target
    assert {path.name for path in target.iterdir()} == {"water@A.dat"}
    assert Path(str(target) + SIDECAR_SUFFIX).is_file()
    facts = header_facts(target)
    assert facts["variable"] == "water"
    assert facts["feature"] == "A"
    assert facts["units"] == "m"
    assert facts["timezone"] == "+00:00"
    assert facts["datum"] == "NAVD88"
    assert facts["feature_id"] == ["A"]
    assert facts["requested_span"] == {"valid_time": SPAN}
    assert facts["retrieved_span"] == {"valid_time": SPAN}
    assert field(target, "timezone") == "+00:00"
    assert field(target, "units") == "m"
    assert field(target, "timestep") == "PT1H"
    assert field(target, "time_stamp_position") == "instantaneous"
    assert field(target, "crs") == "EPSG:4326"
    assert field(target, "feature_id") == ["A"]
    back = swmm_series.read(target)
    assert list(back.indexes["time"]) == list(HOURLY)
    assert list(back["feature"].values) == ["A"]
    assert back["water"].values[:, 0].tolist() == [1.0, 2.0, 3.0]


@pytest.mark.parametrize("key", REQUIRED)
def test_each_key_of_the_request_left_out_is_refused(tmp_path, key):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match=key):
        deliver(source, "swmm_time_series", target, settings(**{key: ...}), run_context=products.RUN)
    assert not target.exists()


def test_all_missing_and_unknown_keys_are_named_in_one_refusal(tmp_path):
    target = tmp_path / "out"
    request = {"missing_inside": "interpolate", "colour": "red", "size": 3}
    with pytest.raises(DeliveryError) as caught:
        deliver(tmp_path / "absent.nc", "swmm_time_series", target, request, run_context=products.RUN)
    message = str(caught.value)
    # Without a use, only the keys that every use requires are known to be missing.
    assert "missing units, clock, run_period, use;" in message
    assert "colour" in message and "size" in message
    assert "absent.nc" not in message
    assert not target.exists()


def test_an_unknown_request_key_is_refused(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="colour"):
        deliver(source, "swmm_time_series", target, settings(colour="red"), run_context=products.RUN)
    assert not target.exists()


@pytest.mark.parametrize("form", ["parquet", "netcdf"])
def test_a_format_that_is_not_a_delivery_form_is_refused(tmp_path, form):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match=form):
        deliver(source, form, target, settings(), run_context=products.RUN)
    assert not target.exists()


@pytest.mark.parametrize("key", ["missing_inside", "missing_ends"])
def test_dry_is_refused_for_a_water_level(tmp_path, key):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="dry"):
        deliver(source, "swmm_time_series", target, settings(**{key: "dry"}), run_context=products.RUN)
    assert not target.exists()


def test_a_treatment_that_the_registry_does_not_list_is_refused(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="fill"):
        deliver(source, "swmm_time_series", target, settings(missing_inside="fill"), run_context=products.RUN)
    assert not target.exists()


@pytest.mark.parametrize("datum", ["NGVD29", None])
def test_a_product_on_another_datum_or_without_one_is_refused(tmp_path, datum):
    source = products.source(tmp_path / "source.nc", datum=datum)
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="datum"):
        deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert not target.exists()


def test_a_vertical_datum_other_than_the_products_is_refused(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="datum"):
        deliver(source, "swmm_time_series", target, settings(vertical_datum="NGVD29"), run_context=products.RUN)
    assert not target.exists()


def test_a_product_made_on_the_models_datum_is_delivered(tmp_path):
    source = products.source(tmp_path / "source.nc", datum={"water": "NAVD88"})
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert header_facts(target)["datum"] == "NAVD88"
    assert field(target, "datum") == {"water": "NAVD88"}


@pytest.mark.parametrize("shape", ["absent", "empty"])
def test_a_gap_is_refused_without_a_treatment_and_delivered_with_interpolate(tmp_path, shape):
    if shape == "absent":
        source = products.source(
            tmp_path / "source.nc",
            {"water": [1.0, 3.0]},
            times=pd.to_datetime(["2024-01-01 00:00", "2024-01-01 02:00"]),
        )
    else:
        source = products.source(tmp_path / "source.nc", {"water": [[1.0], [np.nan], [3.0]]})
    refused = tmp_path / "refused"
    with pytest.raises(DeliveryError) as caught:
        deliver(source, "swmm_time_series", refused, settings(), run_context=products.RUN)
    message = str(caught.value)
    assert "water" in message and "A" in message
    assert "2024-01-01T01:00:00Z" in message
    assert "missing_inside" in message
    assert not refused.exists()

    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, settings(missing_inside="interpolate"), run_context=products.RUN)
    assert rows_of(target) == [
        ["01/01/2024", "00:00:00", "1.0"],
        ["01/01/2024", "01:00:00", "2.0"],
        ["01/01/2024", "02:00:00", "3.0"],
    ]
    assert [step["decision"] for step in steps(target)] == [
        "delivery_form",
        "delivery_missing_inside",
        "delivery_units",
        "delivery_clock",
    ]
    inside = next(step for step in steps(target) if step["decision"] == "delivery_missing_inside")
    assert inside["settings"]["times"] == {"water": {"A": [["2024-01-01T01:00:00Z", "2024-01-01T01:00:00Z"]]}}


def test_a_product_shorter_than_the_run_is_refused_without_a_treatment_and_delivered_with_hold(tmp_path):
    source = products.source(
        tmp_path / "source.nc", {"water": [1.0, 2.0]}, times=pd.to_datetime(["2024-01-01 00:00", "2024-01-01 01:00"])
    )
    request = settings(run_period=["2023-12-31 23:30", "2024-01-01 02:30"])
    refused = tmp_path / "refused"
    with pytest.raises(DeliveryError) as caught:
        deliver(source, "swmm_time_series", refused, request, run_context=products.RUN)
    message = str(caught.value)
    assert "water" in message and "A" in message
    assert "missing_ends" in message
    assert "2023-12-31T23:30:00Z" in message and "2024-01-01T02:30:00Z" in message
    assert not refused.exists()

    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, {**request, "missing_ends": "hold"}, run_context=products.RUN)
    back = swmm_series.read(target)
    expected = pd.to_datetime(
        [
            "2023-12-31 23:30",
            "2024-01-01 00:00",
            "2024-01-01 01:00",
            "2024-01-01 02:00",
            "2024-01-01 02:30",
        ]
    )
    assert list(back.indexes["time"]) == list(expected)
    assert back["water"].values[:, 0].tolist() == [1.0, 1.0, 2.0, 2.0, 2.0]
    ends = next(step for step in steps(target) if step["decision"] == "delivery_missing_ends")
    assert ends["settings"]["times"] == {
        "water": {
            "A": [
                ["2023-12-31T23:30:00Z", "2023-12-31T23:30:00Z"],
                ["2024-01-01T02:00:00Z", "2024-01-01T02:30:00Z"],
            ]
        }
    }


def test_a_series_without_any_reading_is_refused(tmp_path):
    # A product must hold a valid value in each variable, so one feature's series can be empty
    # while another feature of the same product is valid.
    source = products.source(
        tmp_path / "source.nc",
        features=("A", "B"),
        rows={"water": [[1.0, np.nan], [2.0, np.nan], [3.0, np.nan]]},
    )
    target = tmp_path / "out"
    with pytest.raises(DeliveryError) as caught:
        deliver(
            source,
            "swmm_time_series",
            target,
            settings(missing_inside="interpolate", missing_ends="hold"),
            run_context=products.RUN,
        )
    message = str(caught.value)
    assert "water" in message and "B" in message and "reading" in message
    assert "2024-01-01T00:00:00Z" in message and "2024-01-01T02:00:00Z" in message
    assert not target.exists()


def test_a_stamp_off_the_time_step_is_refused(tmp_path):
    source = products.source(
        tmp_path / "source.nc", {"water": [1.0, 2.0]}, times=pd.to_datetime(["2024-01-01 00:00", "2024-01-01 00:30"])
    )
    target = tmp_path / "out"
    request = settings(
        run_period=["2024-01-01 00:00", "2024-01-01 00:30"], missing_inside="interpolate", missing_ends="hold"
    )
    with pytest.raises(DeliveryError, match="time step"):
        deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert not target.exists()


@pytest.mark.parametrize(
    ("timestep", "times"),
    [
        ("P1M", pd.date_range("2024-01-01", periods=3, freq="MS")),
        ("P1Y", pd.date_range("2020-01-01", periods=3, freq="YS")),
    ],
)
def test_a_timestep_without_a_fixed_length_is_refused(tmp_path, timestep, times):
    source = products.source(
        tmp_path / "source.nc", times=times, timestep=timestep, time_stamp_position="interval_start"
    )
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="timestep"):
        deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert not target.exists()


def test_the_interpolated_row_is_written_and_swmm_reports_it(tmp_path):
    source = products.source(
        tmp_path / "source.nc", {"water": [1.0, 3.0]}, times=pd.to_datetime(["2024-01-01 00:00", "2024-01-01 02:00"])
    )
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, settings(missing_inside="interpolate"), run_context=products.RUN)
    assert rows_of(target) == [
        ["01/01/2024", "00:00:00", "1.0"],
        ["01/01/2024", "01:00:00", "2.0"],
        ["01/01/2024", "02:00:00", "3.0"],
    ]
    report = swmm_model.run(target / "water@A.dat", units="CMS", invert=-10.0)
    assert [stamp for stamp, _ in report] == [stamp.to_pydatetime() for stamp in HOURLY]
    assert [value for _, value in report] == pytest.approx([1.0, 2.0, 3.0])
    inside = next(step for step in steps(target) if step["decision"] == "delivery_missing_inside")
    assert inside["settings"]["times"]["water"]["A"] == [["2024-01-01T01:00:00Z", "2024-01-01T01:00:00Z"]]


@pytest.mark.parametrize(("units", "flow_units", "factor"), [("m", "CMS", 1.0), ("ft", "CFS", 1 / 0.3048)])
def test_swmm_reports_the_elevations_in_the_unit_of_the_model(tmp_path, units, flow_units, factor):
    source = products.source(tmp_path / "source.nc", {"water": [1.0, 2.0, 3.0]})
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, settings(units=units), run_context=products.RUN)
    report = swmm_model.run(target / "water@A.dat", units=flow_units, invert=-10.0)
    assert [value for _, value in report] == pytest.approx([1.0 * factor, 2.0 * factor, 3.0 * factor])
    assert header_facts(target)["units"] == units
    unit = next(step for step in steps(target) if step["decision"] == "delivery_units")
    expected = {"from": "m", "multiply_by": 1.0} if units == "m" else {"from": "m", "divide_by": 0.3048}
    assert unit["settings"]["factors"] == {"water": expected}


def test_an_offset_clock_shifts_the_written_stamps_and_is_recorded(tmp_path):
    source = products.source(tmp_path / "source.nc")
    request = settings(clock="-05:00", run_period=["2023-12-31 19:00", "2023-12-31 21:00"])
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert header_facts(target)["timezone"] == "-05:00"
    assert field(target, "timezone") == "-05:00"
    assert rows_of(target) == [
        ["12/31/2023", "19:00:00", "1.0"],
        ["12/31/2023", "20:00:00", "2.0"],
        ["12/31/2023", "21:00:00", "3.0"],
    ]
    back = swmm_series.read(target)
    assert list(back.indexes["time"]) == list(HOURLY)
    clock = next(step for step in steps(target) if step["decision"] == "delivery_clock")
    assert clock["settings"]["clock"] == "-05:00"
    assert clock["settings"]["utc_offsets"] == ["-05:00"]
    assert clock["settings"]["run_period"] == ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]


def test_a_zone_clock_with_one_offset_is_recorded_as_that_offset(tmp_path):
    source = products.source(tmp_path / "source.nc")
    request = settings(clock="America/New_York", run_period=["2023-12-31 19:00", "2023-12-31 21:00"])
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert field(target, "timezone") == "-05:00"
    assert header_facts(target)["timezone"] == "-05:00"
    clock = next(step for step in steps(target) if step["decision"] == "delivery_clock")
    assert clock["settings"]["clock"] == "America/New_York"
    assert clock["settings"]["utc_offsets"] == ["-05:00"]


def test_an_unknown_clock_is_refused(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="Mars"):
        deliver(source, "swmm_time_series", target, settings(clock="Mars"), run_context=products.RUN)
    assert not target.exists()


def test_a_clock_whose_offset_changes_in_the_delivery_is_refused(tmp_path):
    times = pd.date_range("2024-03-10 05:00", periods=5, freq="h")
    source = products.source(tmp_path / "source.nc", {"water": [1.0, 2.0, 3.0, 4.0, 5.0]}, times=times)
    request = settings(clock="America/New_York", run_period=["2024-03-10 00:00", "2024-03-10 04:00"])
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="offset"):
        deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert not target.exists()


def test_a_clock_whose_offset_changes_and_returns_between_stamps_is_refused(tmp_path):
    times = pd.to_datetime(["2024-01-01 00:00", "2024-12-31 00:00"])
    source = products.source(tmp_path / "source.nc", {"water": [1.0, 2.0]}, times=times, timestep="P365D")
    request = settings(
        clock="America/New_York",
        run_period=["2024-01-01 00:00", "2024-12-31 00:00"],
        missing_ends="hold",
    )
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="offset"):
        deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert not target.exists()


@pytest.mark.parametrize(
    ("clock", "run_period"),
    [
        ("UTC", ["2024-01-01 00:00"]),
        ("UTC", "2024-01-01 00:00"),
        ("UTC", ["2024-01-01 00:00", "2024-01-01 01:00", "2024-01-01 02:00"]),
        ("UTC", ["2024-01-01 00:00+00:00", "2024-01-01 02:00"]),
        ("UTC", ["2024-01-01 02:00", "2024-01-01 00:00"]),
        ("UTC", ["2024-01-01 01:00", "2024-01-01 01:00"]),
        ("America/New_York", ["2024-03-10 01:00", "2024-03-10 02:30"]),
        ("America/New_York", ["2024-11-03 00:30", "2024-11-03 01:30"]),
    ],
    ids=["one-time", "a-string", "three-times", "offset", "backwards", "equal", "skipped", "repeated"],
)
def test_a_run_period_that_is_not_two_clear_times_on_the_clock_is_refused(tmp_path, clock, run_period):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    request = settings(clock=clock, run_period=run_period)
    with pytest.raises(DeliveryError, match="run_period"):
        deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert not target.exists()


def test_steps_record_both_treatments_units_and_clock_in_order(tmp_path):
    source = products.source(
        tmp_path / "source.nc", {"water": [1.0, 3.0]}, times=pd.to_datetime(["2024-01-01 00:00", "2024-01-01 02:00"])
    )
    request = settings(
        run_period=["2024-01-01 00:00", "2024-01-01 03:00"],
        missing_inside="interpolate",
        missing_ends="hold",
    )
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, request, run_context=products.RUN)
    assert [step["decision"] for step in steps(target)] == [
        "delivery_form",
        "delivery_missing_inside",
        "delivery_missing_ends",
        "delivery_units",
        "delivery_clock",
    ]


def test_a_treatment_that_changes_nothing_is_not_recorded(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    deliver(
        source,
        "swmm_time_series",
        target,
        settings(missing_inside="interpolate", missing_ends="hold"),
        run_context=products.RUN,
    )
    assert [step["decision"] for step in steps(target)] == ["delivery_form", "delivery_units", "delivery_clock"]


def test_the_source_payload_and_sidecar_are_unchanged(tmp_path):
    source = products.source(tmp_path / "source.nc")
    digest = payload_digest(source)
    sidecar = Path(str(source) + SIDECAR_SUFFIX).read_bytes()
    target = tmp_path / "out"
    deliver(
        source,
        "swmm_time_series",
        target,
        settings(missing_inside="interpolate", missing_ends="hold"),
        run_context=products.RUN,
    )
    assert payload_digest(source) == digest
    assert Path(str(source) + SIDECAR_SUFFIX).read_bytes() == sidecar


def test_a_refusal_leaves_nothing_beside_the_source(tmp_path):
    source = products.source(tmp_path / "source.nc")
    before = sorted(path.name for path in tmp_path.iterdir())
    target = tmp_path / "out"
    with pytest.raises(DeliveryError):
        deliver(source, "swmm_time_series", target, settings(units="mm"), run_context=products.RUN)
    assert sorted(path.name for path in tmp_path.iterdir()) == before
    assert not target.exists()


def test_a_refusal_inside_the_writer_leaves_no_file(tmp_path):
    source = products.source(tmp_path / "source.nc", {"water": [1.0, np.inf, 3.0]})
    before = sorted(path.name for path in tmp_path.iterdir())
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="infinite"):
        deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert not target.exists()
    assert not Path(str(target) + SIDECAR_SUFFIX).exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_an_existing_target_is_refused_and_left_untouched(tmp_path):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    target.write_text("keep", encoding="utf-8")
    with pytest.raises(DeliveryError, match="already exists"):
        deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert target.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("product_class", ["grid", "trajectory"])
def test_a_class_whose_fields_do_not_match_is_refused(tmp_path, product_class):
    source = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError):
        deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN, product_class=product_class)
    assert not target.exists()


def test_load_reads_the_record_and_units_with_the_delivery_dimensions(tmp_path):
    source = products.source(tmp_path / "source.nc", units={"water": "m"})
    data, fields = load(source)
    assert data["water"].dims == ("time", "feature")
    assert data["water"].attrs["units"] == "m"
    assert list(data["feature"].values) == ["A"]
    assert fields["units"] == {"water": "m"}
    assert fields["feature_id"] == ["A"]
    assert fields["feature_authority"] == "NOAA CO-OPS"
    assert fields["timezone"] == "UTC"
    assert fields["timestep"] == "PT1H"
    assert fields["retrieved_span"] == {"valid_time": SPAN}


def test_load_expands_a_single_series_product_to_the_feature_dimension(tmp_path):
    source = products.source(tmp_path / "source.nc", features=None, feature_id="A")
    data, fields = load(source)
    assert data["water"].dims == ("time", "feature")
    assert list(data["feature"].values) == ["A"]
    assert fields["feature_id"] == "A"


def test_marks_are_kept_as_coordinates_and_not_written_as_measured_values(tmp_path):
    source = products.source(
        tmp_path / "source.nc",
        features=("A", "B"),
        rows={"water": [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]},
        marks={
            "flag": (("time", "feature"), np.array([[0, 1], [1, 0], [0, 0]], dtype="int8")),
            "latitude": ("feature", np.array([10.0, 20.0])),
        },
    )
    data, _ = load(source)
    assert set(map(str, data.data_vars)) == {"water"}
    assert "flag" in data.coords and "latitude" in data.coords
    target = tmp_path / "out"
    deliver(source, "swmm_time_series", target, settings(), run_context=products.RUN)
    assert {path.name for path in target.iterdir()} == {"water@A.dat", "water@B.dat"}
    back = swmm_series.read(target)
    assert set(map(str, back.data_vars)) == {"water"}
    assert list(back["feature"].values) == ["A", "B"]


def test_load_refuses_a_product_in_another_timezone(tmp_path):
    source = products.source(tmp_path / "source.nc", timezone="America/New_York")
    with pytest.raises(DeliveryError, match="UTC"):
        load(source)


def test_load_refuses_a_grid_without_feature_id(tmp_path):
    source = products.grid(tmp_path / "grid.nc")
    with pytest.raises(DeliveryError, match="feature_id"):
        load(source)


def test_load_refuses_a_feature_id_count_that_differs(tmp_path):
    source = products.source(
        tmp_path / "source.nc",
        rows={"water": [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]},
        features=("A", "B"),
        feature_id=["A"],
    )
    with pytest.raises(DeliveryError, match="feature_id"):
        load(source)


def test_load_refuses_a_repeated_feature_name(tmp_path):
    source = products.source(
        tmp_path / "source.nc",
        rows={"water": [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]},
        features=("A", "A"),
        feature_id=["A", "A"],
    )
    with pytest.raises(DeliveryError, match="repeat"):
        load(source)


@pytest.mark.parametrize(
    "times",
    [
        ["2024-01-01 01:00", "2024-01-01 00:00", "2024-01-01 02:00"],
        ["2024-01-01 00:00", "2024-01-01 00:00", "2024-01-01 01:00"],
    ],
    ids=["decreasing", "repeated"],
)
def test_load_refuses_stamps_that_do_not_increase(tmp_path, times):
    source = products.source(
        tmp_path / "source.nc",
        times=pd.to_datetime(times),
        extent={"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]},
    )
    with pytest.raises(DeliveryError, match="increase"):
        load(source)
