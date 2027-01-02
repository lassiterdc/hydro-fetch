"""Yearly zarr stores of format 2, of which the retrieval holds some parts.

Each year is opened over the files of the records through ``CheckedStore``, with its own
divisions, and the years are joined in time. Opening reads the descriptions and coordinates
and no value of the field.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import rioxarray  # noqa: F401  # registers the .rio accessor
import xarray as xr

from hydro_fetch.acquisition.checked_store import CheckedStore
from hydro_fetch.failures import RetrievalError
from hydro_fetch.normalization.grid import match
from hydro_fetch.normalization.readers import SourceFileError
from hydro_fetch.product.grid import Grid

if TYPE_CHECKING:
    from hydro_fetch.acquisition.input import InputFile
    from hydro_fetch.normalization.sources import Description

__all__ = ["FIELD", "REQUIRED", "read"]

FIELD = {"array": str}
REQUIRED = ("packed", "grid")

_DIMS = ("time", "latitude", "longitude")


def _year(name: str, files: dict[str, InputFile], description: Description, grid: Grid) -> xr.Dataset:
    """Open one store, check what it states about the field and match it with the grid."""
    one = next(iter(files.values()))
    # A record gives each file its path under the root of the raw store.
    root = one.path.parents[len(PurePosixPath(one.facts.path).parts) - 1]
    paths = {key: item.facts.path for key, item in files.items()}
    array = description.field["array"]
    try:
        opened = xr.open_zarr(
            CheckedStore(root, paths, paths), consolidated=True, zarr_format=2, mask_and_scale=False, chunks={}
        )
        number = opened[array].transpose(*_DIMS)
        coordinates = {dim: opened[dim].values for dim in _DIMS}
    except (OSError, ValueError, KeyError) as error:
        raise SourceFileError(
            f"{name}: cannot be read as a store with {array} on {', '.join(_DIMS)}: {error}"
        ) from error
    attrs = number.attrs
    for entry, found, stated in (
        ("unit", attrs.get("units"), (description.unit,)),
        ("step", attrs.get("scale_factor"), (description.packed,)),
        ("code", attrs.get("missing_value"), tuple(description.codes)),
        ("offset", attrs.get("add_offset", 0), (0,)),
    ):
        if found not in stated:
            wanted = " or ".join(repr(value) for value in stated)
            raise SourceFileError(
                f"{name}: {array} states the {entry} {found!r}, the description of {description.dataset} {wanted}"
            )
    data = xr.Dataset(
        {"number": (_DIMS, number.data)},
        coords={**coordinates, "source_file": ("time", [name] * number.sizes["time"])},
    )
    return match(data, description, grid, name)


def read(files: Sequence[InputFile], description: Description, quantity: str, grid: Grid) -> xr.Dataset:
    """Open the stores of the years among ``files``, on the registered grid and with no value read.

    Raises:
        RetrievalError: No file is given.
        SourceFileError: A file is in no store, or a store states another unit, step, code or grid.
    """
    if not files:
        raise RetrievalError(f"{description.dataset}: there is no file to read")
    years: dict[str, dict[str, InputFile]] = {}
    for item in files:
        store, _, key = item.facts.name.partition("/")
        if not store.endswith(".zarr") or not key:
            raise SourceFileError(f"{item.facts.name}: is not a file of a yearly store")
        years.setdefault(store, {})[key] = item
    # Each year has already been matched to the same registered grid.
    parts = [_year(Path(store).name, years[store], description, grid) for store in sorted(years)]
    data = (
        parts[0]
        if len(parts) == 1
        else xr.concat(parts, dim="time", data_vars="all", coords="minimal", compat="override")
    )
    return data.rio.write_crs(grid.crs)
