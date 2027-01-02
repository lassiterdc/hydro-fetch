"""GRIB2 files with one field of one time each, plain or packed with gzip.

Opening reads the header of each file. A field is decoded when its values are asked for.
Nothing is written beside a raw file.
"""

from __future__ import annotations

import gzip
import re
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import dask
import dask.array as da
import eccodes
import numpy as np
import rioxarray  # noqa: F401  # registers the .rio accessor
import xarray as xr

from hydro_fetch.failures import RetrievalError
from hydro_fetch.markers import replaces
from hydro_fetch.normalization.grid import TOLERANCE_CELLS, check_coordinates, match
from hydro_fetch.normalization.readers import SourceFileError
from hydro_fetch.product.grid import Grid

if TYPE_CHECKING:
    from hydro_fetch.acquisition.input import InputFile
    from hydro_fetch.normalization.sources import Description, NameTime

__all__ = ["FIELD", "REQUIRED", "name_time", "read"]

FIELD = {"discipline": int, "category": int, "number": int}
REQUIRED = ("name_time", "grid")

_KEYS = ("discipline", "parameterCategory", "parameterNumber")


@contextmanager
def _message(path: Path, name: str) -> Iterator[Any]:
    """Open the one GRIB2 message of a file, refusing a file that is not whole."""
    try:
        data = path.read_bytes()
        if name.endswith(".gz"):
            data = gzip.decompress(data)
    except (OSError, EOFError, zlib.error) as error:
        raise SourceFileError(f"{name}: cannot be unpacked: {error}") from error
    # Section 0 states the edition in octet 8 and the length of the message in octets 9 to 16.
    if not (
        data[:4] == b"GRIB"
        and data[7:8] == b"\x02"
        and data[-4:] == b"7777"
        and int.from_bytes(data[8:16], "big") == len(data)
    ):
        raise SourceFileError(f"{name}: is not one whole GRIB2 message; it may be cut short")
    handle = None
    try:
        handle = eccodes.codes_new_from_message(data)
        yield handle
    except eccodes.CodesInternalError as error:
        raise SourceFileError(f"{name}: cannot be read as GRIB2: {error}") from error
    finally:
        if handle is not None:
            eccodes.codes_release(handle)


def _axis(handle: Any, name: str, count: int, which: str, sign: int, step: float, tolerance: float) -> np.ndarray:
    """Return the coordinates of one axis from the first and last place and the step of the header."""
    first = eccodes.codes_get(handle, f"{which}OfFirstGridPointInDegrees")
    last = eccodes.codes_get(handle, f"{which}OfLastGridPointInDegrees")
    if which == "longitude":
        last = first + sign * ((sign * (last - first)) % 360)
    increment = eccodes.codes_get(handle, f"{'i' if which == 'longitude' else 'j'}DirectionIncrementInDegrees")
    if (last - first) * sign <= 0 or not abs(increment - abs(step)) <= tolerance:
        raise SourceFileError(
            f"{name}: the header states {which}s from {first} to {last} in steps of {sign * increment}, "
            f"the description steps of {step}"
        )
    return np.linspace(first, last, count)


@replaces(
    "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:169-181",
    pair_id="mrms-name-time",
)
def name_time(name: str, stated: NameTime) -> datetime | None:
    """Return the time the name of a file states in the form of `stated`, or None."""
    found = re.search(stated.pattern, name.rsplit("/", 1)[-1])
    try:
        return datetime.strptime(found[1], stated.format) if found else None
    except ValueError:
        return None


def _open(item: InputFile, description: Description, grid: Grid) -> tuple[np.datetime64, str, tuple[int, int]]:
    """Check the header of one file and return its time, name and shape. No value is decoded."""
    name = item.facts.name
    pattern, stated = description.grid, description.name_time
    assert pattern is not None and stated is not None  # `REQUIRED`
    with _message(item.path, name) as handle:
        found = tuple(eccodes.codes_get(handle, key) for key in _KEYS)
        wanted = tuple(description.field[key] for key in FIELD)
        if found != wanted:
            raise SourceFileError(
                f"{name}: holds the field discipline {found[0]} category {found[1]} number {found[2]}, the "
                f"description of {description.dataset} states {wanted[0]}/{wanted[1]}/{wanted[2]}"
            )
        columns, rows = eccodes.codes_get(handle, "Ni"), eccodes.codes_get(handle, "Nj")
        if (
            eccodes.codes_get(handle, "gridType") != "regular_ll"
            or eccodes.codes_get(handle, "numberOfDataPoints") != columns * rows
            or eccodes.codes_get(handle, "bitmapPresent")
            or eccodes.codes_get(handle, "jPointsAreConsecutive")
            or eccodes.codes_get(handle, "alternativeRowScanning")
        ):
            raise SourceFileError(f"{name}: is not a full regular grid written row by row, without a bitmap")
        x = _axis(
            handle,
            name,
            columns,
            "longitude",
            -1 if eccodes.codes_get(handle, "iScansNegatively") else 1,
            pattern.x.step,
            TOLERANCE_CELLS * (grid.x[1] - grid.x[0]) / grid.nx,
        )
        y = _axis(
            handle,
            name,
            rows,
            "latitude",
            1 if eccodes.codes_get(handle, "jScansPositively") else -1,
            pattern.y.step,
            TOLERANCE_CELLS * (grid.y[1] - grid.y[0]) / grid.ny,
        )
        check_coordinates(x, y, description, grid, name)
        date, clock, second = (eccodes.codes_get(handle, key) for key in ("dataDate", "dataTime", "second"))
    time = datetime.strptime(f"{date}{clock:04d}{second:02d}", "%Y%m%d%H%M%S")
    named = name_time(name, stated)
    if named != time:
        raise SourceFileError(f"{name}: the header states the time {time}, the file name states {named}")
    return np.datetime64(time, "ns"), name, (rows, columns)


def _decode(path: Path, name: str, shape: tuple[int, int]) -> np.ndarray:
    with _message(path, name) as handle:
        values = eccodes.codes_get_values(handle)
    if values.size != shape[0] * shape[1]:
        raise SourceFileError(f"{name}: holds {values.size} values for {shape[0] * shape[1]} cells")
    return values.reshape(shape)


@replaces(
    "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:134-168",
    pair_id="mrms-day-files",
)
def read(files: Sequence[InputFile], description: Description, quantity: str, grid: Grid) -> xr.Dataset:
    """Open one file for each time, on the registered grid and with no value decoded.

    Raises:
        RetrievalError: No file is given.
        SourceFileError: A file is not whole, holds another field or grid, or its header states
            another time than its name.
    """
    if not files:
        raise RetrievalError(f"{description.dataset}: there is no file to read")
    opened = sorted(((*_open(item, description, grid), item.path) for item in files), key=lambda one: (one[0], one[1]))
    fields = [
        da.from_delayed(dask.delayed(_decode)(path, name, shape), shape=shape, dtype=np.float64)
        for _, name, shape, path in opened
    ]
    pattern = description.grid
    assert pattern is not None
    rows, columns = opened[0][2]
    data = xr.Dataset(
        {"number": (("time", "latitude", "longitude"), da.stack(fields))},
        coords={
            "time": np.array([time for time, *_ in opened]),
            # Every header was compared with the stated pattern, so the pattern stands for all.
            "latitude": pattern.y.first + pattern.y.step * np.arange(rows),
            "longitude": pattern.x.first + pattern.x.step * np.arange(columns),
            "source_file": ("time", np.array([name for _, name, *_ in opened])),
        },
    )
    return match(data, description, grid, opened[0][1]).rio.write_crs(grid.crs)
