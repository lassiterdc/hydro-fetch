"""Tests of the SWMM time series form: its files, its header and SWMM reading them."""

from __future__ import annotations

import dataclasses
import json
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.delivery import header
from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.delivery.form import Form
from hydro_fetch.delivery.swmm_series import EXTENSION, FORMAT, FORMS, check, read, write
from hydro_fetch.product.profile import load_profile

from . import swmm_model

STAMPS = pd.date_range("2024-01-01 00:00:00", periods=3, freq="h")
SETTINGS = {"use": "water_level", "vertical_datum": "NAVD88", "units": "m"}


def make(
    rows: dict[str, Any],
    *,
    features: tuple[str, ...] = ("A",),
    times: Any = None,
    units: Any = "m",
    datum: Any = "NAVD88",
) -> xr.Dataset:
    """Build a time_series dataset over three hourly UTC stamps."""
    stamps = STAMPS if times is None else pd.DatetimeIndex(times)
    coords = {"time": stamps, "feature": list(features)}
    variables = {}
    for name, values in rows.items():
        array = np.asarray(values, dtype="float64").reshape(len(stamps), len(features))
        attrs: dict[str, Any] = {"units": units}
        if datum is not None:
            attrs["datum"] = datum
        variables[name] = (("time", "feature"), array, attrs)
    return xr.Dataset(variables, coords=coords)


def record_fields(
    variables: tuple[str, ...] | list[str],
    *,
    units: Any = "m",
    datum: Any = "NAVD88",
    timezone: str = "UTC",
    feature_id: tuple[str, ...] = ("A",),
) -> dict[str, str]:
    """Return record fields as canonical JSON text, as the emit seam passes them to a writer."""
    names = list(variables)
    if isinstance(units, dict):
        unit_fact: Any = units
    elif len(names) > 1:
        unit_fact = dict.fromkeys(names, units)
    else:
        unit_fact = units
    return {
        "conforms_to": json.dumps("https://example.org/profile/1.1"),
        "source_list": json.dumps(["source"]),
        "step_list": json.dumps([]),
        "requested_span": json.dumps({"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}),
        "retrieved_span": json.dumps({"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}),
        "chain_complete": json.dumps(True),
        "code_identity": json.dumps("code"),
        "config_identity": json.dumps("config"),
        "units": json.dumps(unit_fact),
        "timestep": json.dumps("PT1H"),
        "timezone": json.dumps(timezone),
        "crs": json.dumps("EPSG:4326"),
        "datum": json.dumps(datum),
        "feature_id": json.dumps(list(feature_id)),
        "feature_authority": json.dumps("NOAA CO-OPS"),
    }


def test_files_read_back_values_stamps_and_names_with_special_characters(tmp_path):
    names = ("water/level @x", "tide@2")
    features = ("station/one", "station two", "station@three")
    source = make(
        {
            names[0]: [
                [1 / 3, -0.30000000000000004, 123456.78901234567],
                [1e-10 / 3, 0.0, -2.5],
                [7.0, 1e-5, 1000000000000000.0],
            ],
            names[1]: [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]],
        },
        features=features,
    )
    target = tmp_path / "series"
    fields = record_fields(names, timezone="UTC", feature_id=features)
    write(source, target, fields=fields, record="{}")

    expected_files = {
        f"{quote(name, safe='')}@{quote(feature, safe='')}{EXTENSION}" for name in names for feature in features
    }
    assert {path.name for path in target.iterdir()} == expected_files
    assert quote("@", safe="") == "%40"

    back = read(target)
    assert set(back.data_vars) == set(names)
    assert list(back["feature"].values) == list(features)
    assert list(back.indexes["time"]) == list(STAMPS)
    for name in names:
        assert back[name].dims == ("time", "feature")
        assert back[name].attrs["units"] == "m"
        assert np.array_equal(back[name].values, source[name].values)


def test_reader_returns_utc_from_the_header_clock(tmp_path):
    source = make({"water": [[1.0], [2.0], [3.0]]})
    target = tmp_path / "series"
    write(source, target, fields=record_fields(["water"], timezone="-05:00"), record="{}")
    rows = [
        line for line in (target / "water@A.dat").read_text(encoding="utf-8").splitlines() if not line.startswith(";")
    ]
    assert rows[0] == "12/31/2023\t19:00:00\t1.0"
    back = read(target)
    assert list(back.indexes["time"]) == list(STAMPS)
    assert np.array_equal(back["water"].values[:, 0], [1.0, 2.0, 3.0])


@pytest.mark.parametrize(("units", "flow_units"), [("m", "CMS"), ("ft", "CFS")])
def test_swmm_reports_the_values_at_their_stamps(tmp_path, units, flow_units):
    values = [1.0, 2.0, 3.0]
    source = make({"water": [[value] for value in values]}, units=units)
    target = tmp_path / "series"
    write(source, target, fields=record_fields(["water"], units=units), record="{}")
    report = swmm_model.run(target / "water@A.dat", units=flow_units, invert=-10.0)
    assert [stamp for stamp, _ in report] == [stamp.to_pydatetime() for stamp in STAMPS]
    assert [value for _, value in report] == pytest.approx(values)


def test_row_at_0100_is_required_by_the_row_test(tmp_path):
    source = make({"water": [[1.0], [5.0], [3.0]]})
    target = tmp_path / "series"
    write(source, target, fields=record_fields(["water"]), record="{}")
    original = (target / "water@A.dat").read_text(encoding="utf-8")
    rows = [line.split("\t") for line in original.splitlines() if not line.startswith(";")]
    assert ["01/01/2024", "01:00:00", "5.0"] in rows
    stamp = pd.Timestamp("2024-01-01 01:00:00").to_pydatetime()
    assert dict(swmm_model.run(target / "water@A.dat"))[stamp] == pytest.approx(5.0)

    missing = tmp_path / "without-row.dat"
    missing.write_text(
        "\n".join(line for line in original.splitlines() if not line.startswith("01/01/2024\t01:00:00\t")) + "\n",
        encoding="utf-8",
    )
    assert dict(swmm_model.run(missing))[stamp] == pytest.approx(2.0)


def test_header_states_the_lowest_value_and_the_invert_rule(tmp_path):
    cases = [(-9.0, -9.0), (-11.0, -10.0)]
    for level, expected in cases:
        source = make({"water": [[level], [level], [level]]})
        target = tmp_path / f"series{level}"
        fields = record_fields(["water"], feature_id=("A",))
        fields["custom"] = json.dumps({"nested": [1, True, None]})
        write(source, target, fields=fields, record="{}")
        series_file = target / "water@A.dat"
        facts = header.parse(series_file.read_text(encoding="utf-8").splitlines())
        assert facts["variable"] == "water"
        assert facts["feature"] == "A"
        assert facts["units"] == "m"
        assert facts["timezone"] == "UTC"
        assert facts["datum"] == "NAVD88"
        assert facts["requested_span"] == {"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}
        assert facts["retrieved_span"] == {"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}
        assert facts["custom"] == {"nested": [1, True, None]}
        assert facts["lowest value"] == level
        assert "invert" in facts["SWMM outfall"]
        assert "lowest" in facts["SWMM outfall"]
        report = swmm_model.run(series_file, invert=-10.0)
        assert [value for _, value in report] == pytest.approx([expected] * 3)


def test_header_is_exact_in_short_lines_and_swmm_runs(tmp_path):
    facts = {
        "long": "x" * 2000,
        "spaces": "two  spaces   and \\ back\\\\slash " + "\\" * 200,
        "lines": "é\n\t ",
        "data": {"k": [1.5, "q r", None, True]},
        "empty": "",
        "edges": " lead ",
        "edge_backslash": "a" * 38 + "\\b",
        "unicode": "汉字 🚀",
    }
    header_lines = header.lines(facts)
    assert header.parse(header_lines) == facts
    assert all(line.isascii() for line in header_lines)
    assert max(len(word) for line in header_lines for word in line.split(" ")) <= header.WORD
    assert max(len(line) for line in header_lines) <= header.LINE
    assert all(line.startswith(";;") for line in header_lines)
    assert any(line.startswith(";;   ") for line in header_lines)

    rows = ["01/01/2024\t00:00:00\t1.0", "01/01/2024\t01:00:00\t2.0", "01/01/2024\t02:00:00\t3.0"]
    series_file = tmp_path / "long.dat"
    series_file.write_text("\n".join([*header_lines, *rows]) + "\n", encoding="utf-8")
    report = swmm_model.run(series_file, invert=-10.0)
    assert [value for _, value in report] == pytest.approx([1.0, 2.0, 3.0])


@pytest.mark.parametrize(
    "values",
    [
        [[1.0], [float("nan")], [3.0]],
        [[1.0], [float("inf")], [3.0]],
        [[1.0], [float("-inf")], [3.0]],
    ],
    ids=["missing", "infinite", "negative-infinite"],
)
def test_writer_refuses_missing_and_infinite_values(tmp_path, values):
    source = make({"water": values})
    target = tmp_path / "series"
    with pytest.raises(DeliveryError):
        write(source, target, fields=record_fields(["water"]), record="{}")
    assert not target.exists()


def test_writer_refuses_a_stamp_with_a_fraction_of_a_second(tmp_path):
    times = pd.DatetimeIndex(
        [
            pd.Timestamp("2024-01-01 00:00:00"),
            pd.Timestamp("2024-01-01 01:00:00.500"),
            pd.Timestamp("2024-01-01 02:00:00"),
        ]
    )
    source = make({"water": [[1.0], [2.0], [3.0]]}, times=times)
    target = tmp_path / "series"
    with pytest.raises(DeliveryError, match="fraction"):
        write(source, target, fields=record_fields(["water"]), record="{}")
    assert not target.exists()


def test_header_reduces_a_fact_stated_per_variable(tmp_path):
    source = make({"a": [[1.0], [2.0], [3.0]], "b": [[4.0], [5.0], [6.0]]})
    units = {"a": "m", "b": "ft"}
    target = tmp_path / "series"
    write(source, target, fields=record_fields(["a", "b"], units=units), record="{}")
    for variable, unit in units.items():
        facts = header.parse((target / f"{variable}@A.dat").read_text(encoding="utf-8").splitlines())
        assert facts["variable"] == variable
        assert facts["feature"] == "A"
        assert facts["units"] == unit


def test_form_contract_and_profile_entry():
    assert set(FORMS[FORMAT].uses) == {"water_level", "rainfall"}
    form = FORMS[FORMAT].uses["water_level"]
    assert {field.name for field in dataclasses.fields(Form)} == {
        "fills_gaps",
        "fixed_offset",
        "name_length",
        "settings",
        "holds_intervals",
        "refuses",
        "check",
        "uses",
    }
    assert dataclasses.is_dataclass(Form)
    assert Form.__dataclass_params__.frozen is True
    assert form.fills_gaps is True
    assert form.fixed_offset is True
    assert form.name_length is None
    assert form.holds_intervals is False
    assert form.settings == ("use", "vertical_datum")
    assert form.check is check
    entry = load_profile().formats[FORMAT]
    assert entry.channel_class == "comment"
    assert entry.writer == "hydro_fetch.delivery.swmm_series:write"
    assert entry.reader == "hydro_fetch.delivery.swmm_series:read"


def test_form_check_accepts_a_matching_datum_and_refuses_others():
    source = make({"water": [[1.0], [2.0], [3.0]]})
    fields = record_fields(["water"])
    check(source, fields, SETTINGS)
    with pytest.raises(DeliveryError, match="units"):
        check(source, fields, {**SETTINGS, "units": "mm/h"})
    with pytest.raises(DeliveryError, match="datum"):
        check(source, fields, {**SETTINGS, "vertical_datum": "NGVD29"})

    no_datum = make({"water": [[1.0], [2.0], [3.0]]}, datum=None)
    no_datum["water"].attrs.pop("datum", None)
    without = record_fields(["water"])
    del without["datum"]
    with pytest.raises(DeliveryError, match="datum"):
        check(no_datum, without, SETTINGS)


def test_form_check_uses_each_variables_recorded_datum():
    source = make({"a": [[1.0], [2.0], [3.0]], "b": [[4.0], [5.0], [6.0]]})
    fields = record_fields(["a", "b"], datum={"a": "NAVD88", "b": "NAVD88"})
    settings = {**SETTINGS, "units": "ft"}
    check(source, fields, settings)
    fields["datum"] = json.dumps({"a": "NAVD88", "b": "NGVD29"})
    with pytest.raises(DeliveryError, match="b"):
        check(source, fields, settings)
