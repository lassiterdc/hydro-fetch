"""The CSV and JSON table forms: one row for each time and feature, marks beside the values.

Both forms write the table ``rows`` builds: ``time`` in the clock of the record and carrying its
UTC offset, ``feature_id``, one column for each variable and one for each mark. A variable or mark
may not take the name of one of the first two columns. The readers take the variable names from
the sidecar, so a mark is read back as a coordinate and never as a measured value. CSV has no
types, so its reader gives a mark back as text; the JSON reader keeps the type of a mark.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.delivery.changes import FEATURE, TIME, DeliveryError, marks
from hydro_fetch.delivery.form import Form
from hydro_fetch.markers import replaces
from hydro_fetch.product.identity import SOURCE_LIST, STEP_LIST
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

__all__ = [
    "FEATURE_ID",
    "FORMATS",
    "FORMS",
    "read_csv",
    "read_json",
    "rows",
    "write_csv",
    "write_json",
]

FEATURE_ID = "feature_id"
FORMATS = ("csv", "json")
_RESERVED = (TIME, FEATURE_ID)
# pandas 3 parses floats exactly by default; its deprecated `float_precision` would warn.
_FLOAT_PRECISION: dict[str, Any] = (
    {} if int(pd.__version__.split(".", 1)[0]) >= 3 else {"float_precision": "round_trip"}
)


def _decoded(value: Any) -> Any:
    """Return a record field's value: decode canonical JSON text, or pass a value through."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _zone(fields: Mapping[str, Any], target: Path) -> str:
    """Return the record's clock, or refuse a timezone that is not a clock name or an offset."""
    value = _decoded(fields.get("timezone", "UTC"))
    if not isinstance(value, str) or not value:
        raise DeliveryError(f"{target}: the timezone {value!r} is not a clock name or an offset")
    return value


def _check_finite(name: str, values: np.ndarray) -> None:
    """Refuse an infinite value in a column of the table."""
    if values.dtype.kind in "fiu":
        infinite = bool(np.isinf(values).any())
    elif values.dtype.kind == "O":
        infinite = any(isinstance(item, float | np.floating) and math.isinf(item) for item in values)
    else:
        infinite = False
    if infinite:
        raise DeliveryError(f"{name}: an infinite value is refused")


def _column(mark: xr.DataArray, shape: tuple[int, int]) -> np.ndarray:
    """Return a mark broadcast to `shape` (time, feature), in the row order of the table."""
    dims = tuple(str(dim) for dim in mark.dims)
    extra = sorted(set(dims) - {TIME, FEATURE})
    if extra:
        raise DeliveryError(f"{mark.name}: a mark lies on {TIME} and {FEATURE} alone, not on {extra}")
    values = np.asarray(mark.values)
    if dims == (FEATURE, TIME):
        values = values.T
    elif dims == (TIME,):
        values = values.reshape(-1, 1)
    elif dims == (FEATURE,):
        values = values.reshape(1, -1)
    elif dims == ():
        values = values.reshape(1, 1)
    elif dims != (TIME, FEATURE):
        raise DeliveryError(f"{mark.name}: a mark on the dimensions {dims} is not supported")
    try:
        return np.broadcast_to(values, shape).reshape(-1)
    except ValueError as exc:
        raise DeliveryError(f"{mark.name}: the mark does not fit the table {shape}: {exc}") from exc


def rows(data: xr.Dataset, clock: str) -> pd.DataFrame:
    """Return the one table both forms write.

    The columns are ``time``, ``feature_id``, one column for each variable and one for each mark.
    A time is ISO 8601 stamped with the UTC offset of `clock`. A variable or mark that takes the
    name of one of the first two columns is refused.
    """
    if TIME not in data.dims or FEATURE not in data.dims:
        raise DeliveryError(f"the data must have the dimensions {TIME} and {FEATURE}")
    if not isinstance(clock, str) or not clock:
        raise DeliveryError(f"clock {clock!r}: not a zone name or an offset")
    index = data.indexes[TIME] if TIME in data.indexes else pd.DatetimeIndex(data[TIME].values)
    try:
        utc = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
        local = utc.tz_convert(clock)
    except (AttributeError, TypeError, ValueError, LookupError) as exc:
        raise DeliveryError(f"clock {clock!r}: not a zone name or an offset: {exc}") from exc
    features = [str(value) for value in data[FEATURE].values]
    variables = [str(name) for name in data.data_vars]
    found = marks(data)
    for name in (*variables, *found):
        if name in _RESERVED:
            raise DeliveryError(f"{name!r}: a variable or mark may not take the column name {name!r}")
    shape = (len(local), len(features))
    columns: dict[str, Any] = {
        TIME: np.repeat([stamp.isoformat() for stamp in local], len(features)),
        FEATURE_ID: np.tile(np.asarray(features, dtype=object), len(local)),
    }
    for name in variables:
        variable = data[name]
        if set(map(str, variable.dims)) != {TIME, FEATURE}:
            raise DeliveryError(f"{name}: a variable must have the dimensions {TIME} and {FEATURE}")
        values = np.asarray(variable.transpose(TIME, FEATURE).values, dtype="float64").reshape(-1)
        _check_finite(name, values)
        columns[name] = values
    for name in found:
        values = _column(data[name], shape)
        _check_finite(name, values)
        columns[name] = values
    return pd.DataFrame(columns, columns=[TIME, FEATURE_ID, *variables, *found])


def _install(path: str | Path, text: str) -> None:
    """Write `text` to `path`, making its directory when it is absent."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273",
    pair_id="csv-level-table",
)
def write_csv(data: xr.Dataset, path: str | Path, *, fields: Mapping[str, Any], record: str) -> None:
    """Write the table as CSV: one header row, no comment lines, a missing value as an empty cell."""
    target = Path(path)
    if not data.data_vars and not (TIME in data.dims and FEATURE in data.dims):
        _install(target, f"{TIME},{FEATURE_ID}\n")
        return
    frame = rows(data, _zone(fields, target))
    _install(target, frame.to_csv(index=False, lineterminator="\n"))


def _scalar(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"cannot write {value!r} as JSON")


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273",
    pair_id="json-station",
)
def write_json(data: xr.Dataset, path: str | Path, *, fields: Mapping[str, Any], record: str) -> None:
    """Write the table as JSON: a list with one object per row, a missing value as null."""
    target = Path(path)
    if not data.data_vars and not (TIME in data.dims and FEATURE in data.dims):
        _install(target, "[]")
        return
    frame = rows(data, _zone(fields, target))
    frame = frame.astype(object).where(pd.notna(frame), None)
    try:
        text = json.dumps(frame.to_dict("records"), ensure_ascii=False, allow_nan=False, default=_scalar)
    except (TypeError, ValueError) as exc:
        raise DeliveryError(f"{target}: cannot write the JSON table: {exc}") from exc
    _install(target, text)


def _record(target: Path) -> tuple[set[str], Any]:
    """Return the variable names and the units the sidecar of `target` records."""
    sidecar = target.with_name(target.name + SIDECAR_SUFFIX)
    try:
        document = json.loads(sidecar.read_text(encoding="utf-8"))
        graph = document["@graph"]
        root = next(entity for entity in graph if isinstance(entity, Mapping) and entity.get("@id") == ROOT_ID)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, StopIteration) as exc:
        raise DeliveryError(f"{target}: cannot read its sidecar {sidecar.name}: {exc}") from exc
    names: set[str] = set()
    for field in (SOURCE_LIST, STEP_LIST):
        try:
            entries = json.loads(root[field])
        except (KeyError, TypeError, ValueError) as exc:
            raise DeliveryError(f"{sidecar.name}: the record field {field} is not readable: {exc}") from exc
        if not isinstance(entries, list):
            raise DeliveryError(f"{sidecar.name}: the record field {field} is not a list")
        for entry in entries:
            final = entry.get("final") if isinstance(entry, Mapping) else None
            if isinstance(final, Mapping) and isinstance(final.get("variables"), list):
                names.update(str(name) for name in final["variables"])
    return names, _decoded(root.get("units"))


def _dataset(frame: pd.DataFrame, names: set[str], units: Any, target: Path) -> xr.Dataset:
    """Build the dataset read from a table: variables as float64, marks as coordinates."""
    columns = [str(column) for column in frame.columns]
    for required in (TIME, FEATURE_ID):
        if required not in columns:
            raise DeliveryError(f"{target}: the table lacks the column {required!r}")
    absent = sorted(names - set(columns))
    if absent:
        raise DeliveryError(f"{target}: the sidecar names variables the table lacks: {', '.join(absent)}")
    if frame.empty:
        return xr.Dataset()
    values = frame.copy()
    for name in sorted(names):
        try:
            values[name] = pd.to_numeric(values[name], errors="raise").astype("float64")
        except (TypeError, ValueError) as exc:
            raise DeliveryError(f"{target}: the variable {name} is not a number: {exc}") from exc
    try:
        stamps = pd.to_datetime(values[TIME], utc=True, format="ISO8601").dt.tz_localize(None)
    except (TypeError, ValueError) as exc:
        raise DeliveryError(f"{target}: a {TIME} is not a time with its offset: {exc}") from exc
    values[TIME] = stamps
    values[FEATURE] = values[FEATURE_ID].astype(str)
    values = values.drop(columns=[FEATURE_ID])
    order = list(dict.fromkeys(values[FEATURE]))
    try:
        dataset = values.set_index([TIME, FEATURE]).to_xarray().sel({FEATURE: order})
    except (KeyError, TypeError, ValueError) as exc:
        raise DeliveryError(f"{target}: cannot build the data of the table: {exc}") from exc
    coordinates = [str(name) for name in dataset.data_vars if str(name) not in names]
    if coordinates:
        dataset = dataset.set_coords(coordinates)
    for name in sorted(names):
        unit = units.get(name) if isinstance(units, Mapping) else units
        if isinstance(unit, str) and unit:
            dataset[name].attrs = {"units": unit}
    return dataset


def read_csv(path: str | Path) -> xr.Dataset:
    """Read the CSV table at `path`, taking the variable names from its sidecar."""
    target = Path(path)
    try:
        header = pd.read_csv(target, nrows=0)
    except (OSError, ValueError, pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
        raise DeliveryError(f"{target}: cannot read the CSV table: {exc}") from exc
    names, units = _record(target)
    columns = [str(column) for column in header.columns]
    absent = sorted(names - set(columns))
    if absent:
        raise DeliveryError(f"{target}: the sidecar names variables the table lacks: {', '.join(absent)}")
    text_columns = [column for column in columns if column not in names and column not in (TIME, FEATURE_ID)]
    types = {FEATURE_ID: str, **dict.fromkeys(text_columns, str)}
    try:
        frame = pd.read_csv(
            target,
            dtype=types,
            keep_default_na=False,
            na_values={name: [""] for name in sorted(names)},
            **_FLOAT_PRECISION,
        )
    except (OSError, ValueError, pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
        raise DeliveryError(f"{target}: cannot read the CSV table: {exc}") from exc
    return _dataset(frame, names, units, target)


def read_json(path: str | Path) -> xr.Dataset:
    """Read the JSON table at `path`, taking the variable names from its sidecar."""
    target = Path(path)
    try:
        records = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise DeliveryError(f"{target}: cannot read the JSON table: {exc}") from exc
    if not isinstance(records, list) or not all(isinstance(item, Mapping) for item in records):
        raise DeliveryError(f"{target}: the JSON table is not a list of objects")
    names, units = _record(target)
    return _dataset(pd.DataFrame(records), names, units, target)


FORMS = {format_name: Form() for format_name in FORMATS}
