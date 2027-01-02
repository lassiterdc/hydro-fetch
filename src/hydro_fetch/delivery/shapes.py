"""The shapefile form: one point for each row of the table, each value as a number and as text.

A delivery is a directory holding ``series.shp`` and its companion files. Each row of the table of
the table forms is a point: x is the coordinate named ``longitude`` and y the coordinate named
``latitude``, in the coordinate system of the record. Each variable has two columns, the number
for a map program and the same value as text with the suffix ``_t``, the shortest text that reads
back to the same 64-bit number. A missing value is empty in both. A float mark that is a flag of
the product, such as a share, has the two columns too. The reader takes the text, and restores the
full names from the sidecar.
"""

from __future__ import annotations

import json
import math
import warnings
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import geopandas
import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.delivery import tables
from hydro_fetch.delivery.changes import FEATURE, TIME, DeliveryError, exact_marks, marks
from hydro_fetch.delivery.form import Form
from hydro_fetch.markers import replaces
from hydro_fetch.product.identity import STEP_LIST
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

__all__ = ["FORMATS", "FORMS", "SERIES", "SUFFIX", "check", "read_shapefile", "write_shapefile"]

FORMATS = ("shapefile",)
SERIES = "series.shp"
SUFFIX = "_t"
NAME_LENGTH = 10
TEXT_LIMIT = 254
TOLERANCE = 1e-15
RELATIVE = 1e-14
POSITION = ("longitude", "latitude")
GEOMETRY = "geometry"
FEATURE_ID = tables.FEATURE_ID
_READ_ERRORS = (OSError, ValueError, RuntimeError)


def _decoded(value: Any) -> Any:
    """Return a record field's value: decode canonical JSON text, or pass a value through."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _clock(fields: Mapping[str, Any], target: Path) -> str:
    """Return the record's clock, or refuse a timezone that is not a clock name or an offset."""
    value = _decoded(fields.get("timezone", "UTC"))
    if not isinstance(value, str) or not value:
        raise DeliveryError(f"{target}: the timezone {value!r} is not a clock name or an offset")
    return value


def _crs(fields: Mapping[str, Any], target: Path) -> str:
    """Return the coordinate system of the record, or refuse a record that states none."""
    value = _decoded(fields.get("crs"))
    if isinstance(value, Mapping):
        stated = {str(item) for item in value.values()}
        if len(stated) != 1:
            raise DeliveryError(f"{target}: the record states no one coordinate system: {value!r}")
        value = stated.pop()
    if not isinstance(value, str) or not value:
        raise DeliveryError(f"{target}: the record states no coordinate system")
    return value


def _require_position(found: Iterable[str]) -> None:
    """Refuse a product whose marks hold no longitude and latitude pair."""
    names = {str(name) for name in found}
    for name in POSITION:
        if name not in names:
            raise DeliveryError(f"{name}: a shapefile needs the position, and the product states no {name}")


def _finite_position(data: xr.Dataset) -> None:
    """Refuse a position that is not a finite number, naming the coordinate and its feature."""
    for name in POSITION:
        mark = data[name]
        try:
            values = np.asarray(mark.values, dtype="float64")
        except (TypeError, ValueError) as exc:
            raise DeliveryError(f"{name}: the position is not a number: {exc}") from exc
        bad = ~np.isfinite(values)
        if not bad.any():
            continue
        dims = tuple(str(dim) for dim in mark.dims)
        if FEATURE in dims:
            axis = dims.index(FEATURE)
            hits = bad.any(axis=tuple(index for index in range(bad.ndim) if index != axis))
            feature = str(data[FEATURE].values[int(np.flatnonzero(hits)[0])])
            raise DeliveryError(f"{name}: the position of feature {feature!r} is not a number")
        raise DeliveryError(f"{name}: the position is not a number")


def check(data: xr.Dataset, fields: Mapping[str, Any], settings: Mapping[str, Any]) -> None:
    """Refuse a product that states no finite position to place each point at."""
    _require_position(marks(data))
    _finite_position(data)


def _short_positions(fields: Mapping[str, Any]) -> dict[str, str]:
    """Return the short name the shorten step gave each position coordinate."""
    literal = {name: name for name in POSITION}
    steps = _decoded(fields.get(STEP_LIST))
    if not isinstance(steps, list):
        return literal
    columns: dict[str, str] = {}
    for step in steps:
        if not isinstance(step, Mapping) or step.get("decision") != "delivery_names":
            continue
        settings = step.get("settings")
        if isinstance(settings, Mapping) and isinstance(settings.get("columns"), Mapping):
            columns = {str(short): str(full) for short, full in settings["columns"].items()}
    if not columns:
        return literal
    shorts = {full: short for short, full in columns.items()}
    return {name: shorts.get(name, name) for name in POSITION}


def _text(value: float) -> str:
    """Return the shortest text that reads back to the same 64-bit number, or empty when missing."""
    return "" if math.isnan(value) else repr(float(value))


def _check_texts(frame: pd.DataFrame) -> None:
    """Refuse a text longer than a column of a shapefile holds."""
    for name in frame.columns:
        lengths = [len(value.encode("utf-8")) for value in frame[name].tolist() if isinstance(value, str)]
        if lengths and max(lengths) > TEXT_LIMIT:
            raise DeliveryError(f"{name}: a text of {max(lengths)} bytes is longer than {TEXT_LIMIT} bytes")


def _table(data: xr.Dataset, clock: str, variables: list[str], positions: Mapping[str, str]) -> pd.DataFrame:
    """Return the columns of the shapefile's table: the positions, the numbers and the texts."""
    frame = tables.rows(data, clock)
    columns: dict[str, Any] = {
        TIME: frame[TIME].to_numpy(),
        FEATURE_ID: frame[FEATURE_ID].to_numpy(),
    }
    for name in variables:
        values = frame[name].to_numpy(dtype="float64")
        columns[name] = values
        columns[name + SUFFIX] = [_text(value) for value in values]
    for name in frame.columns:
        if name not in (TIME, FEATURE_ID, *variables):
            columns[str(name)] = frame[name].to_numpy()
    for full, short in positions.items():
        if short not in columns:
            raise DeliveryError(f"{full}: the shapefile has no column for the position {full}")
    return pd.DataFrame(columns)


def _same_number(value: Any, read: Any) -> bool:
    """Whether a written value reads back as the same number, exactly."""
    if isinstance(value, float):
        if math.isnan(value):
            return isinstance(read, float) and math.isnan(read)
        return not isinstance(read, bool) and read == value
    if isinstance(value, bool):
        return isinstance(read, bool | np.bool_) and bool(read) == value
    return not isinstance(read, bool) and read == value


def _verify_numbers(name: str, original: pd.Series, got: np.ndarray) -> None:
    """Refuse a column of numbers that does not read back the same, naming the column and the value."""
    written = original.to_numpy()
    if written.shape != got.shape:
        raise DeliveryError(f"{name}: the shapefile holds {got.size} value(s) for {written.size}")
    for value, read in zip(written.tolist(), got.tolist(), strict=True):
        if not _same_number(value, read):
            raise DeliveryError(f"{name}: the shapefile reads back {read!r} for the value {value!r}")


def _verify(target: Path, asked: list[str], table: pd.DataFrame, variables: list[str]) -> None:
    """Read the written shapefile back and refuse a renamed column or a changed number."""
    try:
        back = geopandas.read_file(target / SERIES)
    except _READ_ERRORS as exc:
        raise DeliveryError(f"{target}: cannot read the written shapefile: {exc}") from exc
    written = [str(name) for name in back.columns if str(name) != str(back.geometry.name)]
    if written != asked:
        raise DeliveryError(f"{target}: the shapefile holds the columns {written}, not {asked}")
    for name in variables:
        value = np.asarray(table[name], dtype="float64")
        got = np.asarray(back[name].to_numpy(), dtype="float64")
        missing = np.isnan(value)
        if got.shape != value.shape or not np.array_equal(np.isnan(got), missing):
            raise DeliveryError(f"{name}: the shapefile holds no reading where the product holds one")
        change = np.abs(got - value)
        differs = ~missing & (change > TOLERANCE) & (change > RELATIVE * np.abs(value))
        if differs.any():
            index = int(np.flatnonzero(differs)[0])
            raise DeliveryError(
                f"{name}: the shapefile reads back {float(got[index])!r} for the value {float(value[index])!r}"
            )
    for name in asked:
        if name in variables or name in (TIME, FEATURE_ID):
            continue
        if pd.api.types.is_bool_dtype(table[name]) or pd.api.types.is_numeric_dtype(table[name]):
            _verify_numbers(name, table[name], back[name].to_numpy())


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273",
    pair_id="shapefile-gage-point",
)
def write_shapefile(data: xr.Dataset, path: str | Path, *, fields: Mapping[str, Any], record: str) -> None:
    """Write the table as a shapefile: one point for each row, each value as a number and as text."""
    target = Path(path)
    if not data.data_vars and TIME not in data.dims:
        # An empty delivery, and the probe `emit` runs to learn that this writer makes a directory.
        target.mkdir(parents=True, exist_ok=True)
        empty = geopandas.GeoDataFrame(
            {"time": pd.Series(dtype="object"), FEATURE_ID: pd.Series(dtype="object")},
            geometry=[],
            crs=None,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            empty.to_file(target / SERIES)
        return
    # The columns written as a number and as text.
    variables = [*(str(name) for name in data.data_vars), *exact_marks(data)]
    positions = _short_positions(fields)
    table = _table(data, _clock(fields, target), variables, positions)
    x = np.asarray(table.pop(positions[POSITION[0]]), dtype="float64")
    y = np.asarray(table.pop(positions[POSITION[1]]), dtype="float64")
    if GEOMETRY in table.columns:
        raise DeliveryError(f"{GEOMETRY!r}: a column may not take the name of the geometry column")
    _check_texts(table)
    asked = [str(name) for name in table.columns]
    frame = geopandas.GeoDataFrame(table, geometry=geopandas.points_from_xy(x, y), crs=_crs(fields, target))
    target.mkdir(parents=True, exist_ok=True)
    frame.to_file(target / SERIES)
    _verify(target, asked, table, variables)


def _root(target: Path) -> Mapping[str, Any]:
    """Return the root entity of the sidecar of the artifact at `target`."""
    sidecar = target.with_name(target.name + SIDECAR_SUFFIX)
    try:
        document = json.loads(sidecar.read_text(encoding="utf-8"))
        graph = document["@graph"]
        return next(entity for entity in graph if isinstance(entity, Mapping) and entity.get("@id") == ROOT_ID)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, StopIteration) as exc:
        raise DeliveryError(f"{target}: cannot read its sidecar {sidecar.name}: {exc}") from exc


def _steps(root: Mapping[str, Any], target: Path) -> list[Mapping[str, Any]]:
    """Return the steps the record states, in the order they were applied."""
    try:
        steps = json.loads(root[STEP_LIST])
    except (KeyError, TypeError, ValueError) as exc:
        raise DeliveryError(f"{target}: the record field {STEP_LIST} is not readable: {exc}") from exc
    if not isinstance(steps, list):
        raise DeliveryError(f"{target}: the record field {STEP_LIST} is not a list")
    return [step for step in steps if isinstance(step, Mapping)]


def _record(target: Path) -> tuple[list[str], dict[str, str], str, Any]:
    """Return the variable names, the full names, the suffix and the units the sidecar records."""
    root = _root(target)
    steps = _steps(root, target)
    names: list[str] = []
    for step in reversed(steps):
        final = step.get("final")
        if isinstance(final, Mapping) and isinstance(final.get("variables"), list):
            names = [str(name) for name in final["variables"]]
            break
    columns: dict[str, str] = {}
    suffix = SUFFIX
    for step in steps:
        if step.get("decision") != "delivery_names":
            continue
        settings = step.get("settings")
        if isinstance(settings, Mapping):
            stated = settings.get("columns")
            if isinstance(stated, Mapping):
                columns = {str(short): str(full) for short, full in stated.items()}
            if isinstance(settings.get("suffix"), str) and settings["suffix"]:
                suffix = settings["suffix"]
    return names, columns, suffix, _decoded(root.get("units"))


def _full(name: str, columns: Mapping[str, str], target: Path) -> str:
    """Return the full name of the column `name`, or refuse a column the record does not name."""
    if name in columns:
        return columns[name]
    raise DeliveryError(f"{target}: the record does not name the column {name!r}")


def _column(name: str, columns: Mapping[str, str], suffix: str) -> tuple[str, bool]:
    """Classify a column: the name it stands for and whether it is an exact-text column.

    The record names every variable and mark, and no exact-text column.
    """
    if suffix and name not in columns and name.endswith(suffix) and name[: -len(suffix)] in columns:
        return name[: -len(suffix)], True
    return name, False


def _mark(column: pd.Series) -> np.ndarray:
    """Return a mark's values, an empty cell of a text column as an empty text."""
    if pd.api.types.is_string_dtype(column) or pd.api.types.is_object_dtype(column):
        return column.fillna("").to_numpy()
    return column.to_numpy()


def read_shapefile(path: str | Path) -> xr.Dataset:
    """Read the shapefile at `path`, taking each value from its text column and its full name from the record."""
    target = Path(path)
    try:
        frame = geopandas.read_file(target / SERIES)
    except _READ_ERRORS as exc:
        raise DeliveryError(f"{target}: cannot read the shapefile: {exc}") from exc
    names, columns, suffix, units = _record(target)
    variables = set(names)
    full_names = {name: _full(name, columns, target) for name in names}
    full_variables = set(full_names.values())
    attributes = [str(name) for name in frame.columns if str(name) != str(frame.geometry.name)]
    for required in (TIME, FEATURE_ID):
        if required not in attributes:
            raise DeliveryError(f"{target}: the shapefile lacks the column {required!r}")
    values: dict[str, Any] = {TIME: frame[TIME], FEATURE_ID: frame[FEATURE_ID].astype(str)}
    classified = {name: _column(name, columns, suffix) for name in attributes}
    # A name that has an exact-text column is read from that column alone.
    texts = variables | {stem for stem, exact in classified.values() if exact}
    for name, (stem, exact) in classified.items():
        if name in (TIME, FEATURE_ID) or name in texts:
            continue
        if exact:
            full = _full(stem, columns, target)
            try:
                values[full] = pd.to_numeric(frame[name], errors="raise").astype("float64")
            except (TypeError, ValueError) as exc:
                raise DeliveryError(f"{target}: the variable {full} is not a number: {exc}") from exc
        else:
            values[_full(name, columns, target)] = _mark(frame[name])
    absent = sorted(full for full in full_variables if full not in values)
    if absent:
        raise DeliveryError(f"{target}: the shapefile holds no text of the variable(s) {', '.join(absent)}")
    table = pd.DataFrame(values)
    if table.empty:
        return xr.Dataset()
    try:
        stamps = pd.to_datetime(table[TIME], utc=True, format="ISO8601").dt.tz_localize(None)
    except (TypeError, ValueError) as exc:
        raise DeliveryError(f"{target}: a {TIME} is not a time with its offset: {exc}") from exc
    table[TIME] = stamps
    table[FEATURE] = table[FEATURE_ID]
    table = table.drop(columns=[FEATURE_ID])
    order = list(dict.fromkeys(table[FEATURE]))
    try:
        dataset = table.set_index([TIME, FEATURE]).to_xarray().sel({FEATURE: order})
    except (KeyError, TypeError, ValueError) as exc:
        raise DeliveryError(f"{target}: cannot build the data of the shapefile: {exc}") from exc
    coordinates = [str(name) for name in dataset.data_vars if str(name) not in full_variables]
    if coordinates:
        dataset = dataset.set_coords(coordinates)
    positions = pd.DataFrame(
        {
            TIME: table[TIME].to_numpy(),
            FEATURE: table[FEATURE].to_numpy(),
            POSITION[0]: np.asarray(frame.geometry.x, dtype="float64"),
            POSITION[1]: np.asarray(frame.geometry.y, dtype="float64"),
        }
    )
    index = dataset.indexes[TIME]
    found: dict[str, Any] = {}
    for name in POSITION:
        if positions.groupby(FEATURE)[name].nunique(dropna=False).max() > 1:
            # The position moves over time, so each row keeps the point it was written with.
            grid = positions.pivot(index=TIME, columns=FEATURE, values=name).reindex(index=index, columns=order)
            if bool(grid.isna().to_numpy().any()):
                raise DeliveryError(f"{target}: the shapefile holds no {name} for every time and feature")
            found[name] = ((TIME, FEATURE), grid.to_numpy(dtype="float64"))
        else:
            one = positions.drop_duplicates(FEATURE).set_index(FEATURE)
            if set(one.index) != set(order):
                raise DeliveryError(f"{target}: the shapefile holds no one {name} for each feature")
            found[name] = (FEATURE, one.loc[order, name].to_numpy(dtype="float64"))
    dataset = dataset.assign_coords(found)
    for short, full in sorted(full_names.items()):
        unit = units.get(short) if isinstance(units, Mapping) else units
        if isinstance(unit, str) and unit:
            dataset[full].attrs = {"units": unit}
    return dataset


FORMS = {format_name: Form(name_length=NAME_LENGTH, check=check) for format_name in FORMATS}
