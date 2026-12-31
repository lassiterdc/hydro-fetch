# Ported from multidriver-swg tests/correspondence/compare.py at commit e585beefc8,
# licensed AGPL-3.0-or-later (see LICENSE).
"""Decide whether a new side's value matches its reference value under a licence.

An equivalence test runs the legacy code and the new code in one session and compares what each
returns. This is the single comparison entry point: ``compare(licences, old, new)`` takes two
mappings of named outputs and reports, for each output, whether it agrees, the largest absolute
difference, and the counts of places missing on both sides, missing on one side (with those places)
and compared. A different set of names is a difference.

The values it handles are numpy arrays and scalars (number, boolean, date, time span, text or object
dtypes) and xarray ``DataArray`` and ``Dataset`` objects, judged by their labels as well as their
data. A container the policy does not name -- a pandas ``DataFrame``, a list, a dict -- is refused
with ``TypeError`` naming its type, so a legacy structure errors instead of comparing. The pandas
kinds and the ``outside`` stand-in of the source file are removed.

The rules, under both licences unless stated:

- A different kind, class, dtype or shape never matches. Neither side is reshaped or broadcast,
  since broadcasting lets one row stand in for a whole table of identical rows; the shape is
  compared before any value is read.
- Dtype counts, including a date's or time span's unit; the width of a numpy string does not.
- Numbers are compared in two steps: first the places of missing values (NaN in numeric data, NaT
  in a date or time span), then the remaining values. A place missing on one side only is a
  difference, a place missing on both sides matches, and every place is counted. A zero compared
  count is inapplicable, never agreement.
- ``Tolerance`` loosens the compared numeric values of numeric arrays and nothing else. Booleans,
  dates, time spans, text, objects, labels, names and attrs stay exact under it.
- Labels count: for xarray the dimensions, the coordinates (the same set of names on both sides,
  each one compared exactly), the name, the attrs, and every data variable's own attrs. The order in
  which a ``Dataset`` lists its dimensions and variables plays no part.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import xarray as xr

from hydro_fetch.equivalence.licence import Exact

ACCEPTED = (
    "a Python int, float or complex; a numpy array or scalar whose dtype is a number, a boolean, a date, "
    "a time span, text or object; an xarray DataArray or Dataset"
)

_NUMPY_KINDS = "iufcbMmUSO"  # the numpy dtype kinds a licence compares
_PRECISION = 2**53  # the largest integer magnitude a float64 holds exactly


@dataclass(frozen=True)
class Place:
    """One data cell: the data variable that holds it, and its index there.

    ``variable`` is None for a bare numpy value and for a DataArray's data, and the data variable's
    name for a Dataset. ``index`` is empty for a scalar and has one entry for each dimension.
    """

    variable: Hashable | None
    index: tuple[int, ...]

    def __str__(self) -> str:
        holder = "" if self.variable is None else str(self.variable)
        return f"{holder}[{', '.join(str(position) for position in self.index)}]"


@dataclass(frozen=True)
class OutputResult:
    """What comparing one named output found.

    ``agrees`` says whether every participating property matches under the output's licence, and
    ``largest_difference`` is the largest absolute difference over the compared numeric cells (None
    when no numeric cell was compared). The counts cover the output's data cells: ``missing_both``,
    ``missing_one_side`` with its ``missing_places``, and ``compared``. ``inapplicable`` marks a
    comparison that compared nothing at all, which is never agreement.
    """

    name: str
    agrees: bool
    largest_difference: float | None
    missing_both: int
    missing_one_side: int
    missing_places: tuple[Place, ...]
    compared: int

    @property
    def inapplicable(self) -> bool:
        """True when no cell was compared; a zero compared count is never agreement."""
        return self.compared == 0


@dataclass(frozen=True)
class Comparison:
    """What comparing two mappings of named outputs found."""

    outputs: dict[str, OutputResult]
    only_old: tuple[str, ...]
    only_new: tuple[str, ...]

    @property
    def agrees(self) -> bool:
        """True when both sides name the same outputs, at least one output was compared, and every output agrees."""
        return (
            bool(self.outputs)
            and not self.only_old
            and not self.only_new
            and all(result.agrees and not result.inapplicable for result in self.outputs.values())
        )


class _Tally:
    """The population counts and the largest difference accumulated for one output."""

    def __init__(self) -> None:
        self.missing_both = 0
        self.missing_places: list[Place] = []
        self.compared = 0
        self.largest: float | None = None

    def difference(self, amount: float | None) -> None:
        if amount is not None and (self.largest is None or amount > self.largest):
            self.largest = amount


def compare(licences: Mapping[str, Any], old: Mapping[str, Any], new: Mapping[str, Any]) -> Comparison:
    """Compare two mappings of named outputs, each output under its licence.

    ``licences`` maps an output name to its licence; an output it does not name is compared under
    ``Exact()``. Raises ``TypeError`` naming the type of any value no licence handles.
    """
    old_names, new_names = set(old), set(new)
    outputs = {
        name: _compare_output(name, licences.get(name, Exact()), old[name], new[name])
        for name in sorted(old_names & new_names, key=str)
    }
    return Comparison(
        outputs=outputs,
        only_old=tuple(sorted(old_names - new_names, key=str)),
        only_new=tuple(sorted(new_names - old_names, key=str)),
    )


def _compare_output(name: str, licence: Any, reference: Any, value: Any) -> OutputResult:
    tally = _Tally()
    agrees = _admits(licence, reference, value, tally)
    return OutputResult(
        name=name,
        agrees=agrees,
        largest_difference=tally.largest,
        missing_both=tally.missing_both,
        missing_one_side=len(tally.missing_places),
        missing_places=tuple(tally.missing_places),
        compared=tally.compared,
    )


# ---- the kind of a value, and the refusal of every other type ----


def _kind(value: Any) -> str | None:
    """Name the kind of `value` among those a licence handles, or return None for anything else.

    The numpy kind covers arrays whose type is exactly `numpy.ndarray`, numpy scalars, and Python
    ints, floats and complexes (Python's bool counts as an int), provided the dtype is one this
    module handles. An ndarray subclass such as a masked array is turned away, because treating it
    as a plain array would throw away what the subclass carries, such as the mask.
    """
    if isinstance(value, xr.DataArray):
        return "DataArray"
    if isinstance(value, xr.Dataset):
        return "Dataset"
    numpy_value = type(value) is np.ndarray or isinstance(value, np.generic | int | float | complex)
    if numpy_value and np.asarray(value).dtype.kind in _NUMPY_KINDS:
        return "numpy"
    return None


def _require_kind(value: Any) -> str:
    """Return the kind of `value`, or raise `TypeError` with its type's name when no licence handles it."""
    kind = _kind(value)
    if kind is None:
        detail = f" of dtype {value.dtype}" if isinstance(value, np.ndarray | np.generic) else ""
        raise TypeError(
            f"no licence handles a value of type {type(value).__name__!r}{detail}; a licence handles {ACCEPTED}"
        )
    return kind


# ---- admits: the walk over a value's labels and data ----


def _admits(licence: Any, reference: Any, value: Any, tally: _Tally, variable: Hashable | None = None) -> bool:
    """Refuse unhandled types, then dispatch on the reference's kind to the matching comparison."""
    kind = _require_kind(reference)
    if _require_kind(value) != kind or (kind != "numpy" and type(value) is not type(reference)):
        return False
    if kind == "numpy":
        return _numpy_admits(licence, reference, value, tally, variable)
    if kind == "DataArray":
        return _data_array_admits(licence, reference, value, tally)
    return _dataset_admits(licence, reference, value, tally)


def _numpy_admits(licence: Any, reference: Any, value: Any, tally: _Tally, variable: Hashable | None) -> bool:
    """Compare a numpy array, a numpy scalar or a Python number: shape first, then its data."""
    reference_array, value_array = np.asarray(reference), np.asarray(value)
    if reference_array.shape != value_array.shape:
        return False
    return _leaf_admits(licence, reference_array, value_array, tally, variable)


def _leaf_admits(
    licence: Any,
    reference: np.ndarray,
    value: np.ndarray,
    tally: _Tally,
    variable: Hashable | None,
) -> bool:
    """Compare one piece of data (a numpy array), counting its data cells in `tally`."""
    kind = reference.dtype.kind
    if kind not in _NUMPY_KINDS:
        raise TypeError(f"no licence handles an array of dtype {reference.dtype}; a licence handles {ACCEPTED}")
    if reference.shape != value.shape:
        return False
    if kind in "US":
        if value.dtype.kind != kind:
            return False
        tally.compared += int(reference.size)
        return bool((reference == value).all())
    if reference.dtype != value.dtype:
        return False
    if kind == "O":
        return _objects_admit(reference, value, tally, variable)
    if kind in "Mm":
        return _times_admit(reference, value, tally, variable)
    if kind == "b":
        tally.compared += int(reference.size)
        return bool((reference == value).all())
    return _numbers_admit(licence, reference, value, tally, variable)


def _numbers_admit(
    licence: Any,
    reference: np.ndarray,
    value: np.ndarray,
    tally: _Tally,
    variable: Hashable | None,
) -> bool:
    """Compare numeric arrays in two steps: the places of missing values, then the remaining values."""
    if reference.dtype.kind in "fc":
        reference_missing, value_missing = np.isnan(reference), np.isnan(value)
    else:
        reference_missing = np.zeros(reference.shape, dtype=bool)
        value_missing = reference_missing.copy()
    tally.missing_both += int((reference_missing & value_missing).sum())
    one_side = reference_missing ^ value_missing
    _add_missing_places(tally, one_side, variable)
    present = ~(reference_missing | value_missing)
    reference_present, value_present = reference[present], value[present]
    tally.compared += int(reference_present.size)
    tally.difference(_largest_difference(reference_present, value_present))
    return not one_side.any() and bool(licence.admits(reference_present, value_present))


def _add_missing_places(tally: _Tally, mask: np.ndarray, variable: Hashable | None) -> None:
    """Record every set place of `mask`, in flat (C) order, as a `Place`."""
    for flat in np.flatnonzero(mask):
        tally.missing_places.append(Place(variable, _index_of(int(flat), mask.shape)))


def _index_of(flat: int, shape: tuple[int, ...]) -> tuple[int, ...]:
    """The index of flat position `flat` in an array of `shape`, in C order."""
    index = []
    remainder = flat
    for size in reversed(shape):
        remainder, position = divmod(remainder, size)
        index.append(position)
    return tuple(reversed(index))


def _beyond_float_precision(arrays: tuple[np.ndarray, ...]) -> bool:
    """True when any integer of the arrays has a magnitude a float64 cannot represent exactly."""
    limit = _PRECISION
    return any(bool(((array >= limit) | (array <= -limit)).any()) for array in arrays)


def _largest_difference(reference: np.ndarray, value: np.ndarray) -> float | None:
    """The largest absolute difference between the compared values, or None when there is none."""
    if reference.size == 0:
        return None
    if reference.dtype.kind in "iu":
        if _beyond_float_precision((reference, value)):
            return float(
                max(abs(int(seen) - int(wanted)) for wanted, seen in zip(reference.flat, value.flat, strict=True))
            )
        return float(np.abs(value.astype("f8") - reference.astype("f8")).max())
    with np.errstate(over="ignore", invalid="ignore"):
        difference = np.abs(value - reference)
    infinite = np.isinf(reference) | np.isinf(value)
    difference = np.where(infinite, np.where(value == reference, 0.0, np.inf), difference)
    return float(difference.max())


def _times_admit(reference: np.ndarray, value: np.ndarray, tally: _Tally, variable: Hashable | None) -> bool:
    """Date or time-span arrays of one dtype: the NaT places first, then every remaining value equal."""
    reference_missing, value_missing = np.isnat(reference), np.isnat(value)
    tally.missing_both += int((reference_missing & value_missing).sum())
    one_side = reference_missing ^ value_missing
    _add_missing_places(tally, one_side, variable)
    present = ~(reference_missing | value_missing)
    tally.compared += int(present.sum())
    return not one_side.any() and bool((reference[present] == value[present]).all())


def _missing(element: Any) -> bool:
    """True when an object-array element marks a gap: None, a NaN float, or a NaT date or time span."""
    if element is None:
        return True
    if isinstance(element, float | np.floating):
        return math.isnan(element)
    if isinstance(element, np.datetime64 | np.timedelta64):
        return bool(np.isnat(element))
    return False


def _objects_admit(reference: np.ndarray, value: np.ndarray, tally: _Tally, variable: Hashable | None) -> bool:
    """Object arrays compared element by element: missing markers counted first, then matching types and values.

    A missing marker (None, a NaN float, a NaT date or time span) facing a value is a place missing on
    one side; two missing markers match only when they have the same type. Every other pair matches
    when it has the same type and `==` gives back a true boolean. When `==` gives back something that
    is not a boolean (an array, say), the element's type is named in a `TypeError` instead of
    guessing what its truth means.
    """
    agrees = True
    for flat, (expected, actual) in enumerate(zip(reference.flat, value.flat, strict=True)):
        expected_missing, actual_missing = _missing(expected), _missing(actual)
        if expected_missing and actual_missing:
            tally.missing_both += 1
            if type(expected) is not type(actual):
                agrees = False
            continue
        if expected_missing or actual_missing:
            tally.missing_places.append(Place(variable, _index_of(flat, reference.shape)))
            agrees = False
            continue
        tally.compared += 1
        if type(expected) is not type(actual):
            agrees = False
            continue
        result = expected == actual
        if not isinstance(result, bool | np.bool_):
            raise TypeError(
                f"comparing two object elements of type {type(expected).__name__} by == gave a "
                f"{type(result).__name__} instead of a boolean; convert the value in the test itself"
            )
        if not result:
            agrees = False
    return agrees


# ---- xarray labels, names and attrs ----


def _attr_value_admits(reference: Any, value: Any) -> bool:
    """Compare one attr value, or one name, with its counterpart: matching types, then matching values.

    Arrays go through the array rules with no tolerance, two float NaNs match, and anything else is
    settled by `==`.
    """
    if type(reference) is not type(value):
        return False
    if isinstance(reference, np.ndarray):
        return _leaf_admits(Exact(), reference, value, _Tally(), None)
    if isinstance(reference, float | np.floating) and math.isnan(reference) and math.isnan(value):
        return True
    return bool(reference == value)


def _attrs_admit(reference: dict, value: dict) -> bool:
    """Attr dictionaries: the same keys on both sides, with each value checked by the attr rule."""
    return set(reference) == set(value) and all(_attr_value_admits(reference[key], value[key]) for key in reference)


def _numpy_data(variable: xr.Variable) -> np.ndarray:
    """The numpy data of an xarray variable, refusing an extension dtype by name."""
    if not isinstance(variable.dtype, np.dtype):
        raise TypeError(f"no licence handles a variable of dtype {variable.dtype}; a licence handles {ACCEPTED}")
    return np.asarray(variable.values)


def _variable_admits(
    licence: Any,
    reference: xr.Variable,
    value: xr.Variable,
    tally: _Tally,
    variable: Hashable | None,
) -> bool:
    """xarray variables: dimension names in order and sizes, then attrs, then the data itself."""
    if reference.dims != value.dims or reference.shape != value.shape:
        return False
    if not _attrs_admit(reference.attrs, value.attrs):
        return False
    return _leaf_admits(licence, _numpy_data(reference), _numpy_data(value), tally, variable)


def _coords_admit(reference: xr.DataArray | xr.Dataset, value: xr.DataArray | xr.Dataset) -> bool:
    """xarray coordinates: one set of names on both sides, every coordinate compared with no tolerance."""
    if set(reference.coords) != set(value.coords):
        return False
    return all(
        _variable_admits(Exact(), reference.coords[name].variable, value.coords[name].variable, _Tally(), None)
        for name in reference.coords
    )


def _data_array_admits(licence: Any, reference: xr.DataArray, value: xr.DataArray, tally: _Tally) -> bool:
    """`DataArray` against `DataArray`: dimension order and shape, coordinates, name, attrs, then data."""
    if reference.dims != value.dims or reference.shape != value.shape:
        return False
    labels = _coords_admit(reference, value) and _attr_value_admits(reference.name, value.name)
    data = _variable_admits(licence, reference.variable, value.variable, tally, None)
    return labels and data


def _dataset_admits(licence: Any, reference: xr.Dataset, value: xr.Dataset, tally: _Tally) -> bool:
    """`Dataset` against `Dataset`: sizes per dimension, variable names, coordinates, attrs, then each variable.

    The sequence in which a `Dataset` lists its dimensions and variables only records how it was
    assembled, so it plays no part; the dimension order inside each variable does.
    """
    if dict(reference.sizes) != dict(value.sizes) or set(reference.data_vars) != set(value.data_vars):
        return False
    labels = _coords_admit(reference, value) and _attrs_admit(reference.attrs, value.attrs)
    data = True
    for name in sorted(reference.data_vars, key=str):
        if not _variable_admits(licence, reference[name].variable, value[name].variable, tally, name):
            data = False
    return labels and data
