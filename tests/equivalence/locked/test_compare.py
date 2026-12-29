"""Tests of comparing named outputs under a licence, across every kind of value it accepts."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from hydro_fetch.equivalence import compare as cmp
from hydro_fetch.equivalence.licence import Exact, Tolerance

LICENCES = (Exact(), Tolerance(1e-9, 0.0))
LICENCE_IDS = ["exact", "tolerance"]


def _data_array() -> xr.DataArray:
    """Two stations by three days of depths, with a gap, the station number and the day as coordinates."""
    return xr.DataArray(
        np.array([[1.0, np.nan, 3.0], [4.0, 5.0, 6.0]]),
        dims=("station", "time"),
        coords={"station": np.array([10, 20]), "time": np.array([1, 2, 3])},
        name="depth",
        attrs={"units": "mm"},
    )


def _dataset() -> xr.Dataset:
    """Three days of rain totals and peak labels, the rain carrying its units."""
    return xr.Dataset(
        {"rain": ("time", np.array([1.0, np.nan, 3.0]), {"units": "mm"}), "peak": ("time", np.array([0, 1, 2]))},
        coords={"time": np.array([10, 20, 30])},
        attrs={"title": "run"},
    )


def _one(reference, value, licence=None):
    result = cmp.compare({"out": licence or Exact()}, {"out": reference}, {"out": value})
    return result.outputs["out"]


def _wrong_xarray_cases() -> dict[str, xr.DataArray]:
    reference = _data_array()
    return {
        "gap to zero": reference.fillna(0.0),
        "moved gap": reference.copy(data=np.array([[1.0, 2.0, 3.0], [np.nan, 5.0, 6.0]])),
        "moved coordinate": reference.assign_coords(station=np.array([10, 21])),
        "other dtype": reference.astype("float32"),
        "other attribute": reference.assign_attrs(units="m"),
        "other dimension order": reference.transpose("time", "station"),
        "broadcast shape": xr.DataArray(
            np.ones((1, 3)), dims=("station", "time"), coords={"time": [1, 2, 3]}, name="depth", attrs={"units": "mm"}
        ),
    }


@pytest.mark.parametrize("licence", LICENCES, ids=LICENCE_IDS)
@pytest.mark.parametrize("case", list(_wrong_xarray_cases()))
def test_every_wrong_xarray_case_is_refused(case, licence):
    result = _one(_data_array(), _wrong_xarray_cases()[case], licence)
    assert not result.agrees


def test_equal_data_with_gaps_agrees():
    reference = _data_array()
    result = _one(reference, reference.copy(deep=True))
    assert result.agrees
    assert not result.inapplicable
    assert result.compared == 5
    assert result.missing_both == 1
    assert result.missing_one_side == 0
    assert result.missing_places == ()
    assert result.largest_difference == 0.0


@pytest.mark.parametrize(
    "value",
    [pd.DataFrame({"a": [1]}), pd.Series([1]), [1, 2], {"a": 1}, "text", None],
    ids=lambda value: type(value).__name__,
)
def test_an_unnamed_container_is_refused_by_its_type_name(value):
    with pytest.raises(TypeError, match=type(value).__name__):
        _one(np.array([1]), value)
    with pytest.raises(TypeError, match=type(value).__name__):
        _one(value, np.array([1]))


def test_an_ndarray_subclass_and_an_unhandled_dtype_are_refused():
    with pytest.raises(TypeError, match="MaskedArray"):
        _one(np.ma.masked_array([1, 2]), np.array([1, 2]))
    structured = np.array([(1, 2)], dtype=[("a", "i4"), ("b", "i4")])
    with pytest.raises(TypeError, match="ndarray"):
        _one(structured, structured.copy())
    extension = xr.DataArray(pd.array([1, None], dtype="Int64"), dims="time")
    with pytest.raises(TypeError, match="Int64"):
        _one(extension, extension.copy())


def test_one_sided_gaps_are_counted_with_their_places():
    reference = _data_array()
    value = reference.copy(data=np.array([[1.0, 2.0, 3.0], [np.nan, 5.0, 6.0]]))
    result = _one(reference, value)
    assert not result.agrees
    assert result.missing_both == 0
    assert result.missing_one_side == 2
    assert [str(place) for place in result.missing_places] == ["[0, 1]", "[1, 0]"]
    assert result.compared == 4


def test_a_comparison_of_nothing_is_inapplicable_not_agreement():
    reference = np.array([np.nan, np.nan])
    result = cmp.compare({}, {"a": reference}, {"a": reference.copy()})
    output = result.outputs["a"]
    assert output.agrees
    assert output.missing_both == 2
    assert output.compared == 0
    assert output.inapplicable
    assert not result.agrees


def test_the_largest_difference_is_measured_and_the_licence_decides():
    reference = np.array([1.0, 2.0, 4.0])
    value = np.array([1.0, 2.0 + 1e-12, 4.0])
    exact = _one(reference, value, Exact())
    loose = _one(reference, value, Tolerance(0.0, 1e-9))
    tight = _one(reference, value, Tolerance(0.0, 1e-13))
    assert not exact.agrees
    assert exact.largest_difference == pytest.approx(1e-12)
    assert loose.agrees
    assert loose.largest_difference == exact.largest_difference
    assert not tight.agrees


def test_an_output_without_a_licence_is_exact():
    result = cmp.compare({}, {"a": np.array([1.0])}, {"a": np.array([1.0 + 1e-12])})
    assert not result.agrees
    assert not result.outputs["a"].agrees


def test_tolerance_loosens_numbers_and_nothing_else():
    tolerance = Tolerance(1e-6, 0.0)
    reference = _data_array().assign_coords(elevation=("station", np.array([1.5, 2.5])))
    nudged = reference.copy(data=reference.values * (1 + 1e-9))
    assert _one(reference, nudged, tolerance).agrees
    drifted = reference.assign_coords(elevation=reference["elevation"] * (1 + 1e-12))
    assert not _one(reference, drifted, tolerance).agrees
    assert not _one(reference, reference.assign_attrs(units="m"), tolerance).agrees
    assert not _one(reference, reference.astype("float32"), tolerance).agrees
    assert not _one(reference, reference.fillna(0.0).assign_coords(reference.coords), tolerance).agrees
    assert not _one(np.array([True, False]), np.array([True, True]), tolerance).agrees
    assert not _one(np.array([10, 20]), np.array([11, 20]), tolerance).agrees


def test_tolerance_checks_large_integers_exactly():
    reference = np.array([2**60], dtype="int64")
    assert _one(reference, reference + 1, Tolerance(0.0, 0.0)).agrees is False
    assert _one(reference, reference.copy(), Tolerance(0.0, 0.0)).agrees
    assert float(2**60) == float(2**60 + 1)  # control: a float check would call these equal


def test_tolerance_does_not_wrap_unsigned_integers():
    reference = np.array([5], dtype="uint8")
    assert _one(reference, np.array([3], dtype="uint8"), Tolerance(0.0, 2.0)).agrees


def test_an_infinity_matches_the_same_infinity_and_nothing_else():
    reference = np.array([np.inf, -np.inf, 1.0])
    assert _one(reference, reference.copy()).agrees
    assert _one(reference, reference.copy(), Tolerance(0.0, 1e-9)).agrees
    result = _one(reference, np.array([np.inf, np.inf, 1.0]))
    assert not result.agrees
    assert result.largest_difference == np.inf
    assert not _one(np.array([np.inf, 1.0]), np.array([1e308, 1.0]), Tolerance(0.0, 1e9)).agrees


def test_shape_is_tested_before_any_value_is_read():
    reference = np.ones((2, 3))
    value = np.ones(3)
    result = _one(reference, value)
    assert not result.agrees
    assert result.compared == 0
    assert np.allclose(value, reference)  # control: a broadcasting comparator would accept


def test_numpy_kinds_and_dtypes():
    assert _one(np.int32(3), np.int32(3)).agrees
    assert not _one(np.int32(3), np.int64(3)).agrees
    assert _one(3, np.int64(3)).agrees
    assert _one(np.array(3.0), 3.0).agrees
    assert _one(1 + 2j, 1 + 2j).agrees
    assert not _one(1 + 2j, 1 - 2j).agrees
    assert _one(2**70, 2**70).agrees
    assert not _one(2**70, 2**70 + 1).agrees


def test_string_width_does_not_participate_but_text_and_bytes_stay_apart():
    narrow = np.array(["ab", "c"], dtype="U2")
    assert _one(narrow, narrow.astype("U5")).agrees
    assert not _one(narrow, np.array(["ax", "c"], dtype="U2")).agrees
    assert not _one(narrow, np.array([b"ab", b"c"], dtype="S2")).agrees


def test_dates_and_time_spans_compare_their_unit_and_their_gaps():
    dates = np.array(["2020-01-01", "NaT", "2020-01-03"], dtype="M8[ns]")
    result = _one(dates, dates.copy())
    assert result.agrees
    assert result.missing_both == 1
    assert result.compared == 2
    assert not _one(dates, dates.astype("M8[s]")).agrees
    moved = np.array(["2020-01-01", "2020-01-02", "NaT"], dtype="M8[ns]")
    gap = _one(dates, moved)
    assert not gap.agrees
    assert [str(place) for place in gap.missing_places] == ["[1]", "[2]"]
    spans = np.array([1, 2], dtype="m8[ms]")
    assert _one(spans, spans.copy()).agrees
    assert not _one(spans, spans.astype("m8[s]")).agrees


def test_object_arrays_compare_element_by_element():
    reference = np.array(["a", None, 3], dtype=object)
    assert _one(reference, reference.copy()).agrees
    moved = np.array(["a", 3, None], dtype=object)
    result = _one(reference, moved)
    assert not result.agrees
    assert [str(place) for place in result.missing_places] == ["[1]", "[2]"]
    assert result.missing_one_side == 2
    assert result.compared == 1
    assert not _one(np.array([None], dtype=object), np.array([np.nan], dtype=object)).agrees
    assert not _one(np.array([1], dtype=object), np.array([1.0], dtype=object)).agrees
    nan = np.array([np.nan, 1.0], dtype=object)
    assert _one(nan, nan.copy()).agrees
    gap = _one(nan, np.array([0.0, 1.0], dtype=object))
    assert not gap.agrees
    assert [str(place) for place in gap.missing_places] == ["[0]"]
    assert gap.missing_one_side == 1
    assert gap.compared == 1
    nat = np.array([np.datetime64("NaT", "ns"), np.timedelta64("NaT", "ns")], dtype=object)
    assert _one(nat, nat.copy()).agrees
    nested = np.empty(2, dtype=object)
    nested[0] = np.array([1, 2])
    nested[1] = np.array([1, 3])
    with pytest.raises(TypeError, match="ndarray"):
        _one(nested, nested.copy())


def test_a_different_class_never_matches():
    class _SubArray(xr.DataArray):
        __slots__ = ()

    class _SubDataset(xr.Dataset):
        __slots__ = ()

    array = xr.DataArray(np.array([1.0]), dims="x")
    dataset = xr.Dataset({"a": ("x", np.array([1.0]))})
    for plain, sub in ((array, _SubArray(array)), (dataset, _SubDataset({"a": ("x", np.array([1.0]))}))):
        assert not _one(plain, sub).agrees
        assert not _one(sub, plain).agrees


def test_an_empty_comparison_is_not_agreement():
    assert not cmp.compare({}, {}, {}).agrees


def test_dataset_rules_and_assembly_order():
    reference = _dataset()
    reordered = xr.Dataset(
        {"peak": ("time", np.array([0, 1, 2])), "rain": ("time", np.array([1.0, np.nan, 3.0]), {"units": "mm"})},
        coords={"time": np.array([10, 20, 30])},
        attrs={"title": "run"},
    )
    result = _one(reference, reordered)
    assert result.agrees
    assert result.compared == 5
    assert result.missing_both == 1
    other_attr = reordered.copy(deep=True)
    other_attr["rain"].attrs["units"] = "m"
    assert not _one(reference, other_attr).agrees
    assert not _one(reference, reordered.assign(extra=("time", np.zeros(3)))).agrees
    moved = reordered.copy(deep=True)
    moved["rain"] = moved["rain"].copy(data=np.array([1.0, 2.0, np.nan]))
    gap = _one(reference, moved)
    assert not gap.agrees
    assert [str(place) for place in gap.missing_places] == ["rain[1]", "rain[2]"]


def test_names_coordinates_and_attrs_compare_exactly():
    reference = _data_array()
    assert not _one(reference, reference.rename("height")).agrees
    assert not _one(reference, reference.drop_vars("station")).agrees
    assert not _one(reference, reference.assign_coords(station=np.array([10.0, 20.0]))).agrees
    assert not _one(reference.assign_attrs(units=1), reference.assign_attrs(units=1.0)).agrees
    nan_attr = reference.assign_attrs(units=np.nan)
    assert _one(nan_attr, nan_attr.copy(deep=True)).agrees
    levels = reference.assign_attrs(levels=np.arange(3))
    assert _one(levels, levels.copy(deep=True)).agrees
    assert not _one(levels, levels.assign_attrs(levels=np.arange(3.0))).agrees


def test_a_different_set_of_names_is_a_difference():
    old = {"a": np.array([1.0]), "b": np.array([2.0])}
    new = {"a": np.array([1.0]), "c": np.array([2.0])}
    result = cmp.compare({}, old, new)
    assert not result.agrees
    assert result.only_old == ("b",)
    assert result.only_new == ("c",)
    assert list(result.outputs) == ["a"]
    assert result.outputs["a"].agrees
    assert cmp.compare({}, old, old.copy()).agrees


def test_a_kind_mismatch_on_one_side_is_a_difference_not_a_crash():
    array = _data_array()
    result = _one(array, array.values)
    assert not result.agrees
    assert result.compared == 0
    assert not _one(np.array([1.0]), np.array([1.0, 2.0])).agrees


def test_the_ported_files_make_no_forbidden_numpy_call():
    forbidden = {"array_equal", "array_equiv", "allclose"}
    for name in ("compare.py", "value_codec.py"):
        source = (Path(cmp.__file__).parent / name).read_text(encoding="utf-8")
        calls = {
            node.func.attr
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in {"np", "numpy"}
        }
        assert not calls & forbidden, name
