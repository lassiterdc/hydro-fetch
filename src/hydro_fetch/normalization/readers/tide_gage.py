"""Replies of the NOAA tide gage service, one JSON file for each request.

The name of a file is the request, ``{station}/{product}/{first}-{last}/{datum}/{unit}/{clock}.json``.
Replies of one station are joined in time before the stations stand side by side. The replies are
small, so they are read when they are opened.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import xarray as xr

from hydro_fetch.failures import ProcessingError, RetrievalError
from hydro_fetch.markers import replaces
from hydro_fetch.normalization.readers import SourceFileError
from hydro_fetch.normalization.repeats import join
from hydro_fetch.product.grid import Grid

if TYPE_CHECKING:
    from hydro_fetch.acquisition.input import InputFile
    from hydro_fetch.normalization.sources import Description

__all__ = ["ENTRY", "FIELD", "REQUIRED", "read"]

FIELD = {"product": str, "clock": str}
REQUIRED = ()
ENTRY = ("stations", "datum")
"""What the entry of the product states and the reader needs."""

# The unit a request names, and what the values of its reply are then in.
_UNITS = {"english": "ft", "metric": "m"}
_PREDICTIONS = "predictions"
# The mark of a row, and what a row without one is called in a description.
_UNMARKED = "unmarked"
_REVIEW = {_UNMARKED: 0, "p": 1, "v": 2}
_NOT_STATED = -1
_REVIEW_ATTRS = {"flag_values": np.array([0, 1, 2], np.int8), "flag_meanings": "not_stated preliminary verified"}
_POSITION = (("longitude", "lon", "degrees_east"), ("latitude", "lat", "degrees_north"))


def _named(item: InputFile, description: Description, datum: str, stations: Sequence[str]) -> str:
    """Return the station a file name states, refusing a request other than the one to read."""
    name = item.facts.name
    parts = name.split("/")
    if len(parts) != 6 or not parts[5].endswith(".json"):
        raise SourceFileError(f"{name}: is not the name of a tide gage request")
    station, product, _, found_datum, unit, clock = (*parts[:5], parts[5].removesuffix(".json"))
    for what, found, wanted in (
        ("product", product, description.field["product"]),
        ("unit", _UNITS.get(unit, unit), description.unit),
        ("clock", clock, description.field["clock"]),
        ("datum", found_datum, datum),
    ):
        if found != wanted:
            raise SourceFileError(f"{name}: is a reply of the {what} {found!r}, not {wanted!r}")
    if station not in stations:
        raise SourceFileError(f"{name}: is a reply of the station {station}, which the entry does not name")
    return station


def _rows(path: Path, name: str, station: str, key: str) -> tuple[list[Any], tuple[float, float] | None]:
    """Return the rows of a reply and, for levels, the longitude and latitude it states."""
    try:
        document = json.loads(path.read_bytes())
        rows = document[key]
        if not isinstance(rows, list):
            raise TypeError("the rows are no list")
        metadata = document.get("metadata")
        inside = None if metadata is None else str(metadata["id"])
        position = None
        if key != _PREDICTIONS:
            position = (float(metadata["lon"]), float(metadata["lat"]))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SourceFileError(f"{name}: cannot be read as a reply with {key}: {error!r}") from error
    if inside not in (None, station):
        raise SourceFileError(f"{name}: names the station {inside} inside, not {station}")
    return rows, position


def _reply(rows: Sequence[Any], name: str, marks: dict[str, tuple[str, ...]], flags: tuple[str, ...]) -> xr.Dataset:
    """Return one reply on ``time``: the numbers, the mark and each of `flags`."""
    count = len(rows)
    times = np.empty(count, dtype="datetime64[ns]")
    number = np.empty(count)
    review = np.zeros(count, dtype=np.int8)
    stated = {flag: np.full(count, _NOT_STATED, dtype=np.int32) for flag in flags}
    for index, row in enumerate(rows):
        try:
            times[index] = np.datetime64(row["t"], "ns")
            text = str(row["v"]).strip()
            number[index] = float(text) if text else np.nan
            mark = row.get("q") or _UNMARKED
            review[index] = _REVIEW[mark]
            found = str(row.get("f") or "").strip()
            if found and flags:
                for flag, value in zip(marks[mark], found.split(","), strict=True):
                    if value.strip():
                        stated[flag][index] = int(value)
        except (KeyError, ValueError, TypeError, AttributeError) as error:
            raise SourceFileError(f"{name}: the row {row!r} cannot be read: {error!r}") from error
    return xr.Dataset(
        {
            "number": ("time", number),
            "review": ("time", review, _REVIEW_ATTRS),
            **{flag: ("time", values) for flag, values in stated.items()},
        },
        coords={"time": times, "source_file": ("time", np.full(count, name))},
    )


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py:207-273",
    pair_id="tide-gage-replies",
)
def read(
    files: Sequence[InputFile],
    description: Description,
    quantity: str,
    grid: Grid | None,
    *,
    stations: Sequence[dict[str, str]],
    datum: str,
) -> xr.Dataset:
    """Return the replies as ``number`` on ``time, feature``, the stations in the order of the entry.

    A station without a reply has no time. Beside the numbers stand ``source_has_time`` and
    ``source_file`` for each station and time, ``review``, the flags of the description and, for
    levels, the ``longitude`` and ``latitude`` of each station.

    Raises:
        RetrievalError: No file is given.
        SourceFileError: A reply is of another product, unit, clock, datum or station, cannot be
            read, or states another position than an earlier one of its station.
        ProcessingError: Two replies hold one time differently.
    """
    if not files:
        raise RetrievalError(f"{description.dataset}: there is no file to read")
    features = [str(station["id"]) for station in stations]
    marks = {mark: tuple(f"flag_{flag}" for flag in names) for mark, names in (description.flags or {}).items()}
    flags = tuple(dict.fromkeys(flag for names in marks.values() for flag in names))
    key = _PREDICTIONS if description.field["product"] == _PREDICTIONS else "data"

    replies: dict[str, list[xr.Dataset]] = {feature: [] for feature in features}
    positions: dict[str, tuple[float, float]] = {}
    for item in sorted(files, key=lambda one: one.facts.name):
        name = item.facts.name
        station = _named(item, description, datum, features)
        rows, position = _rows(item.path, name, station, key)
        if position is not None and positions.setdefault(station, position) != position:
            raise SourceFileError(f"{name}: states the position {position}, an earlier reply {positions[station]}")
        replies[station].append(_reply(rows, name, marks, flags))

    joined = {}
    for station, parts in replies.items():
        if not parts:
            continue
        data = parts[0] if len(parts) == 1 else xr.concat(parts, dim="time", data_vars="all")
        try:
            joined[station], _ = join(data.sortby("time"))
        except ProcessingError as error:
            raise ProcessingError(f"station {station}: {error}") from error

    times = np.unique(np.concatenate([data["time"].values for data in joined.values()]))
    columns = []
    for feature in features:
        data = joined.get(feature)
        if data is None:
            data = _reply([], "", marks, flags)
        present = xr.DataArray(np.isin(times, data["time"].values), dims="time", coords={"time": times})
        fill = {
            "number": np.nan,
            "review": np.int8(0),
            "source_file": "",
            **dict.fromkeys(flags, np.int32(_NOT_STATED)),
        }
        columns.append(data.reindex(time=times, fill_value=fill).assign_coords(source_has_time=present))
    # Each column was reindexed to the same time axis.
    data = xr.concat(columns, dim="feature", data_vars="all", coords="different", compat="equals")
    data = data.assign_coords(feature=features).transpose("time", "feature")
    for name in ("source_has_time", "source_file"):
        values = np.stack([column[name].values for column in columns], axis=1)
        data = data.assign_coords({name: (("time", "feature"), values)})
    if key != _PREDICTIONS:
        for index, (name, _, unit) in enumerate(_POSITION):
            values = np.array([positions.get(feature, (np.nan, np.nan))[index] for feature in features])
            data = data.assign_coords({name: ("feature", values, {"standard_name": name, "units": unit})})
    return data.set_coords(["review", *flags])
