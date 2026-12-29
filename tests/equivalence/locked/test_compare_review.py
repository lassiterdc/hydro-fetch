"""Reviewer tests of the comparator and codec: ways a wrong value could pass."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import compare as cmp
from hydro_fetch.equivalence import value_codec
from hydro_fetch.equivalence.licence import Exact, Tolerance


def _agrees(reference, value, licence=None) -> bool:
    return cmp.compare({"out": licence or Exact()}, {"out": reference}, {"out": value}).outputs["out"].agrees


class _SubArray(xr.DataArray):
    __slots__ = ()


class _SubDataset(xr.Dataset):
    __slots__ = ()


def _subclass_pairs():
    array = xr.DataArray(np.array([1.0]), dims="x")
    variables = {"a": ("x", np.array([1.0]))}
    return [(array, _SubArray(array)), (xr.Dataset(variables), _SubDataset(variables))]


@pytest.mark.parametrize(("reference", "value"), _subclass_pairs(), ids=["DataArray", "Dataset"])
def test_a_different_class_never_matches(reference, value):
    assert not _agrees(reference, value)
    assert not _agrees(value, reference)


@pytest.mark.parametrize(("reference", "value"), _subclass_pairs(), ids=["DataArray", "Dataset"])
def test_the_codec_does_not_store_a_subclass_as_its_base_class(reference, value):
    with pytest.raises(value_codec.CodecError):
        value_codec.encode({"out": value})


@pytest.mark.parametrize("licence", [Exact(), Tolerance(1e-9, 0.0)], ids=["exact", "tolerance"])
def test_none_and_nan_in_an_object_array_are_different_values(licence):
    reference = np.array(["a", None], dtype=object)
    value = np.array(["a", np.nan], dtype=object)
    assert not _agrees(reference, value, licence)


def test_none_and_nan_object_coordinate_labels_are_different():
    reference = xr.DataArray([1.0, 2.0], dims="x", coords={"x": np.array(["a", None], dtype=object)})
    value = xr.DataArray([1.0, 2.0], dims="x", coords={"x": np.array(["a", np.nan], dtype=object)})
    assert not _agrees(reference, value)


@pytest.mark.parametrize("missing", [np.datetime64("NaT"), np.timedelta64("NaT")], ids=["date", "span"])
def test_a_numpy_nat_in_an_object_array_matches_itself(missing):
    reference = np.array([missing, 1], dtype=object)
    assert _agrees(reference, reference.copy())


def test_two_empty_mappings_are_not_agreement():
    assert not cmp.compare({}, {}, {}).agrees


def _reference() -> xr.DataArray:
    return xr.DataArray(
        np.array([[1.0, np.nan, 3.0], [4.0, 5.0, 6.0]]),
        dims=("station", "time"),
        coords={"station": np.array([10, 20]), "time": np.array([1, 2, 3])},
        name="depth",
        attrs={"units": "mm"},
    )


_WRONG = {
    "gap to zero": lambda r: r.fillna(0.0),
    "moved gap": lambda r: r.copy(data=np.array([[1.0, 2.0, 3.0], [np.nan, 5.0, 6.0]])),
    "moved coordinate": lambda r: r.assign_coords(station=np.array([10, 21])),
    "other dtype": lambda r: r.astype("float32"),
    "other attribute": lambda r: r.assign_attrs(units="m"),
    "other dimension order": lambda r: r.transpose("time", "station"),
    "broadcast shape": lambda r: r.isel(station=slice(0, 1)),
}


@pytest.mark.parametrize("case", list(_WRONG))
def test_the_codec_refuses_every_wrong_xarray_read_back(case, monkeypatch):
    reference = _reference()
    wrong = _WRONG[case](reference)
    monkeypatch.setattr(value_codec, "decode", lambda data: {"out": wrong})
    with pytest.raises(value_codec.CodecError, match="exactly"):
        value_codec.encode({"out": reference})


@pytest.mark.parametrize("gap", [None, np.datetime64("NaT", "ns")], ids=["None", "NaT"])
def test_a_one_sided_object_gap_is_counted_with_its_place(gap):
    reference = np.array(["a", gap, 3], dtype=object)
    value = np.array(["a", 3, gap], dtype=object)
    result = cmp.compare({}, {"out": reference}, {"out": value}).outputs["out"]
    assert not result.agrees
    assert result.missing_one_side == 2
    assert [str(place) for place in result.missing_places] == ["[1]", "[2]"]
    assert result.compared == 1
