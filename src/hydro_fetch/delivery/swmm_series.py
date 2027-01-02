"""The SWMM time series form: one comment-headed file per series, and its reader.

A directory holds one file per variable and feature, named ``{variable}@{feature}.dat`` with both
parts percent-encoded. Each row is a tab-separated ``MM/DD/YYYY`` date, ``HH:MM:SS`` time and
value. The header states every record field, the variable, the feature and what the user enters in
the model: the rain gage settings for rainfall, the lowest value and the outfall rule for a level.

Rainfall of a product that states its map has one file for the features with the same map entries
and the same values, named after the first of them, with all of them listed in its header. The
table ``features.csv`` beside the files names the file of each variable and feature.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.delivery import header, rain_gage
from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.delivery.form import SAME_MAP, Form
from hydro_fetch.markers import replaces

__all__ = ["EXTENSION", "FORMAT", "FORMS", "check", "read", "write"]

FORMAT = "swmm_time_series"
EXTENSION = ".dat"
TABLE = "features.csv"
TABLE_COLUMNS = ["variable", "feature", "file"]
NAME_MAX = 255
UNITS = ("m", "ft")
OUTFALL_FACT = (
    "outfall type TIMESERIES; its invert elevation must not lie above the lowest value, "
    "because SWMM raises a lower level to the invert"
)
TIME = "time"
FEATURE = "feature"


def _decoded(value: Any) -> Any:
    """Return a record field's value: decode canonical JSON text, or pass a value through."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _per_variable(value: Any, variable: str, variables: list[str]) -> Any:
    """Reduce a fact stated per variable to `variable` when its keys are the variables."""
    if isinstance(value, Mapping) and value and {str(key) for key in value} == set(variables):
        return {str(key): item for key, item in value.items()}[variable]
    return value


def _clock_stamps(times: Any, zone: Any, target: Path) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """Return the stamps in UTC and on `zone`, refusing a fractional second."""
    if not isinstance(zone, str) or not zone:
        raise DeliveryError(f"{target}: the timezone {zone!r} is not a clock name or an offset")
    try:
        stamps = pd.DatetimeIndex(times)
        utc = stamps.tz_localize("UTC") if stamps.tz is None else stamps.tz_convert("UTC")
        local = utc.tz_convert(zone)
    except (TypeError, ValueError, LookupError) as exc:
        raise DeliveryError(f"{target}: cannot read the stamps on clock {zone!r}: {exc}") from exc
    if bool(np.any(local.nanosecond != 0) or np.any(local.microsecond != 0)):
        raise DeliveryError(f"{target}: a stamp has a fraction of a second")
    return utc, local


def _unique(names: list[str], label: str, target: Path) -> None:
    """Refuse a repeated `label` name, which would write one series over another."""
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise DeliveryError(f"{target}: the {label} name {name!r} is repeated")
        seen.add(name)


def _file_name(name: str, feature: str, target: Path) -> str:
    """Return the encoded file name for one series, refusing one longer than NAME_MAX bytes."""
    file_name = f"{quote(name, safe='')}@{quote(feature, safe='')}{EXTENSION}"
    if len(file_name.encode("utf-8")) > NAME_MAX:
        raise DeliveryError(
            f"{target}: the file name {file_name!r} for {name!r} at {feature!r} is longer than {NAME_MAX} bytes"
        )
    return file_name


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:252-258",
    pair_id="feature-table",
)
@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:308-335",
    pair_id="swmm-dry-rows",
)
@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:336-346",
    pair_id="swmm-rain-files",
)
@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273",
    pair_id="swmm-level-file",
)
def write(data: xr.Dataset, path: str | Path, *, fields: Mapping[str, Any], record: str) -> None:
    """Write `data` as a new directory of ``variable@feature.dat`` files.

    With the attribute ``SAME_MAP``, a rainfall series that equals that of the first feature with
    the same map entries is not written again, and ``features.csv`` names the file of each series.

    `fields` holds the record fields as canonical JSON text; each is stated in every header, with
    a fact stated per variable reduced to that file's variable. Every series and its file name are
    checked before the directory is made: a repeated name, an over-long file name, a missing
    value, an infinite value and a stamp with a fraction of a second are refused, and nothing is
    left on disk.
    """
    target = Path(path)
    if target.exists():
        raise DeliveryError(f"{target}: already exists")
    variables = [str(name) for name in data.data_vars]
    if not variables:
        target.mkdir(parents=True)
        return
    if any(name not in data.dims or name not in data.coords for name in (TIME, FEATURE)):
        raise DeliveryError(f"{target}: the data must have the coordinates {TIME} and {FEATURE}")
    features = [str(value) for value in data[FEATURE].values]
    if not features:
        raise DeliveryError(f"{target}: the data holds no feature")
    _unique(variables, "variable", target)
    _unique(features, "feature", target)
    decoded = {str(name): _decoded(value) for name, value in fields.items()}
    zone = decoded.get("timezone", "UTC")
    times = data[TIME].values
    if len(times) == 0:
        raise DeliveryError(f"{target}: the data holds no time stamp")
    _, local = _clock_stamps(times, zone, target)
    dates = local.strftime("%m/%d/%Y")
    clock = local.strftime("%H:%M:%S")

    same = data.attrs.get(SAME_MAP)
    kinds = {name: _per_variable(decoded.get("quantity_kind"), name, variables) for name in variables}
    # Each file with its variable, its first feature, its values and the features it serves.
    files: dict[str, tuple[str, str, np.ndarray, list[str]]] = {}
    table: list[tuple[str, str, str]] = []
    for name in variables:
        variable = data[name]
        if TIME not in variable.dims or FEATURE not in variable.dims:
            raise DeliveryError(f"{name}: must have the dimensions {TIME} and {FEATURE}")
        values = np.asarray(variable.transpose(TIME, FEATURE).values, dtype="float64")
        shares = same is not None and kinds[name] in rain_gage.RAINFALL_TYPES
        written: dict[str, str] = {}
        for position, feature in enumerate(features):
            column = values[:, position]
            if bool(np.isnan(column).any()):
                raise DeliveryError(f"{name} at feature {feature!r}: a value is missing")
            if bool(np.isinf(column).any()):
                raise DeliveryError(f"{name} at feature {feature!r}: a value is infinite")
            file_name = written.get(same[feature]) if shares else None
            if file_name is None or not np.array_equal(column, files[file_name][2]):
                file_name = written[feature] = _file_name(name, feature, target)
                files[file_name] = (name, feature, column, [])
            files[file_name][3].append(feature)
            table.append((name, feature, file_name))

    grouped = same is not None and any(kind in rain_gage.RAINFALL_TYPES for kind in kinds.values())
    target.mkdir(parents=True)
    for file_name, (name, feature, column, members) in files.items():
        facts: dict[str, Any] = {"variable": name, "feature": feature}
        if grouped:
            facts["features"] = members
        for field_name, value in decoded.items():
            facts[field_name] = _per_variable(value, name, variables)
        kind = kinds[name]
        if kind in rain_gage.RAINFALL_TYPES:
            facts["SWMM rain gage"] = rain_gage.settings_of_gage(kind, facts["units"], facts["timestep"])
        else:
            facts["lowest value"] = float(column.min())
            facts["SWMM outfall"] = OUTFALL_FACT
        rows = (f"{date}\t{time}\t{float(number)!r}" for date, time, number in zip(dates, clock, column, strict=True))
        text = "\n".join([*header.lines(facts), *rows]) + "\n"
        (target / file_name).write_text(text, encoding="utf-8")
    if grouped:
        with (target / TABLE).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(TABLE_COLUMNS)
            writer.writerows(table)


def _read_file(item: Path) -> dict[str, Any]:
    stem = item.name[: -len(EXTENSION)]
    name_part, separator, feature_part = stem.partition("@")
    if not separator:
        raise DeliveryError(f"{item}: its name is not variable@feature{EXTENSION}")
    try:
        text = item.read_text(encoding="utf-8")
        facts = header.parse(text.splitlines())
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise DeliveryError(f"{item}: cannot read its header: {exc}") from exc
    zone = facts.get("timezone", "UTC")
    if not isinstance(zone, str) or not zone:
        raise DeliveryError(f"{item}: its timezone fact {zone!r} is not a clock name or an offset")
    rows = [line.split() for line in text.splitlines() if line.strip() and not line.startswith(";")]
    for parts in rows:
        if len(parts) != 3:
            raise DeliveryError(f"{item}: a row is not a date, a time and a value: {parts!r}")
    try:
        naive = pd.to_datetime([f"{date} {time}" for date, time, _ in rows], format="%m/%d/%Y %H:%M:%S")
        stamps = naive.tz_localize(zone).tz_convert("UTC").tz_localize(None)
    except (TypeError, ValueError, LookupError) as exc:
        raise DeliveryError(f"{item}: cannot read its stamps on clock {zone!r}: {exc}") from exc
    if bool(stamps.duplicated().any()):
        raise DeliveryError(f"{item}: a stamp is repeated")
    values = np.asarray([float(value) for _, _, value in rows], dtype="float64")
    return {
        "variable": unquote(name_part),
        "feature": unquote(feature_part),
        "times": stamps,
        "values": values,
        "facts": facts,
    }


def _listed(table: Path, files: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one series for each row of the table, each read from the file the row names."""
    try:
        with table.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise DeliveryError(f"{table}: cannot read the table: {exc}") from exc
    if not rows or rows[0] != TABLE_COLUMNS:
        raise DeliveryError(f"{table}: its columns are not {', '.join(TABLE_COLUMNS)}")
    series = []
    for row in rows[1:]:
        item = files.get(row[2]) if len(row) == len(TABLE_COLUMNS) else None
        if item is None or item["variable"] != row[0]:
            raise DeliveryError(f"{table}: the row {row!r} names no file of its variable")
        series.append({**item, "feature": row[1]})
    unlisted = sorted(set(files) - {row[2] for row in rows[1:]})
    if unlisted:
        raise DeliveryError(f"{table}: lists no feature of the file(s) {', '.join(unlisted)}")
    return series


def read(path: str | Path) -> xr.Dataset:
    """Read the values, the UTC stamps and the identifiers from the files under `path` alone."""
    target = Path(path)
    if not target.is_dir():
        raise DeliveryError(f"{target}: not a directory of SWMM time series files")
    items = sorted(target.glob(f"*{EXTENSION}"))
    if not items:
        return xr.Dataset()
    files = {item.name: _read_file(item) for item in items}
    table = target / TABLE
    series = _listed(table, files) if table.is_file() else list(files.values())
    seen_pairs: set[tuple[str, str]] = set()
    for item in series:
        pair = (item["variable"], item["feature"])
        if pair in seen_pairs:
            raise DeliveryError(f"{target}: the series {pair[0]!r} at {pair[1]!r} appears in more than one file")
        seen_pairs.add(pair)
    found = sorted({item["feature"] for item in series})
    order: list[str] = []
    for item in series:
        feature_id = item["facts"].get("feature_id")
        if isinstance(feature_id, list):
            wanted = [str(value) for value in feature_id]
            if all(value in found for value in wanted):
                order = wanted
                break
        elif isinstance(feature_id, str) and feature_id in found and len(found) == 1:
            order = [feature_id]
            break
    features = order + [value for value in found if value not in order]
    times = pd.DatetimeIndex(sorted({stamp for item in series for stamp in item["times"]}))
    variables = sorted({item["variable"] for item in series})
    arrays: dict[str, xr.Variable] = {}
    for variable in variables:
        columns: dict[str, pd.Series] = {}
        units: str | None = None
        for item in series:
            if item["variable"] != variable:
                continue
            columns[item["feature"]] = pd.Series(item["values"], index=item["times"], dtype="float64")
            if units is None and isinstance(item["facts"].get("units"), str):
                units = item["facts"]["units"]
        frame = pd.DataFrame(columns)
        frame = frame.reindex(index=times, columns=features)
        attrs = {"units": units} if units is not None else {}
        arrays[variable] = xr.Variable((TIME, FEATURE), frame.to_numpy(dtype="float64"), attrs=attrs)
    coords = {TIME: times, FEATURE: np.asarray(features, dtype=object)}
    return xr.Dataset(arrays, coords=coords)


def check(data: xr.Dataset, fields: Mapping[str, Any], settings: Mapping[str, Any]) -> None:
    """Refuse a request for a water level that does not suit the product or SWMM.

    `data` is the product with the dimensions time and feature, `fields` its record fields as
    canonical JSON text or decoded values, and `settings` the request mapping.
    """
    units = settings.get("units")
    if units not in UNITS:
        raise DeliveryError(f"units {units!r}: a SWMM water level must be in {', '.join(UNITS)}")
    requested = settings.get("vertical_datum")
    if not isinstance(requested, str) or not requested:
        raise DeliveryError(f"vertical_datum {requested!r}: a SWMM water level needs the datum of the model")
    decoded = {str(name): _decoded(value) for name, value in fields.items()}
    kinds = decoded.get("quantity_kind")
    datum = decoded.get("datum")
    if datum == "not applicable":
        datum = None
    for variable in data.data_vars:
        name = str(variable)
        kind = kinds.get(name) if isinstance(kinds, Mapping) else kinds
        if kind in rain_gage.RAINFALL_TYPES:
            raise DeliveryError(f"{name}: its kind is {kind!r}; a water level is a level")
        recorded: Any = datum.get(name) if isinstance(datum, Mapping) else datum
        if recorded is None:
            raise DeliveryError(f"{name}: its recorded datum is absent; the model datum is {requested!r}")
        if str(recorded) != requested:
            raise DeliveryError(f"{name}: its recorded datum {recorded!r} differs from the model datum {requested!r}")


FORMS = {
    FORMAT: Form(
        uses={
            "water_level": Form(
                fills_gaps=True,
                fixed_offset=True,
                settings=("use", "vertical_datum"),
                refuses={"dry": "dry does not suit a water level, because zero is a real elevation"},
                check=check,
            ),
            "rainfall": Form(
                fills_gaps=True,
                fixed_offset=True,
                settings=("use",),
                holds_intervals=True,
                refuses={
                    "hold": "hold does not suit rainfall, because the last interval says nothing about later ones"
                },
                check=rain_gage.check,
            ),
        }
    )
}
