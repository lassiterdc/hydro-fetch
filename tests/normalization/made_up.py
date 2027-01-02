"""Small GRIB2 files and zarr stores in the form of the sources, for the tests of `normalization`.

``small`` copies the shipped registry and descriptions and gives each rainfall dataset a grid of a
few cells cut from the north-west of its own, so that a test writes whole files. ``write_grib2``
and ``write_aorc`` write the files, and ``opened`` records them and opens them with ``open_input``.
"""

from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import eccodes
import numpy as np
import yaml
import zarr

from hydro_fetch.acquisition.input import Input, InputDescription, InputFile, open_input
from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, append
from hydro_fetch.normalization import sources
from hydro_fetch.normalization.readers import grib2
from hydro_fetch.normalization.readers import zarr as zarr_reader
from hydro_fetch.normalization.sources import Description, describe
from hydro_fetch.product import options
from hydro_fetch.product.grid import Grid

COLUMNS, ROWS = 12, 8
_SOURCES = Path(sources.__file__).parent

# West and north edge, and width of a cell, of the small grid of each dataset.
_CORNERS = {
    "mrms_v12": (-130.0, 55.0, 0.01),
    "mrms_pass2_1hr": (-130.0, 55.0, 0.01),
    "aorc": (-130 - 1 / 240, 20 - 1 / 240 + ROWS / 120, 1 / 120),
}


def small_grid(dataset: str) -> dict[str, Any]:
    west, north, cell = _CORNERS[dataset]
    return {
        "crs": "EPSG:4326",
        "x": [west, west + COLUMNS * cell],
        "y": [north - ROWS * cell, north],
        "nx": COLUMNS,
        "ny": ROWS,
    }


@dataclass(frozen=True)
class Setup:
    registry: Any
    folder: Path

    def description(self, dataset: str) -> Description:
        return describe(dataset, registry=self.registry, folder=self.folder)

    def grid(self, dataset: str) -> Grid:
        return self.registry.datasets[dataset].grid


def small(folder: Path, **entries: Any) -> Setup:
    """The shipped registry on small grids, with the entries given, and a copy of the descriptions."""
    raw = yaml.safe_load(Path(options.REGISTRY_PATH).read_text(encoding="utf-8"))
    for dataset in _CORNERS:
        raw["datasets"][dataset]["grid"] = small_grid(dataset)
    raw["datasets"].update(entries)
    described = folder / "sources"
    described.mkdir(parents=True)
    for path in _SOURCES.glob("*.yaml"):
        (described / path.name).write_bytes(path.read_bytes())
    registry_path = folder / "options.yaml"
    registry_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return Setup(options.load_registry(registry_path), described)


def write_grib2(
    path: Path,
    time: datetime,
    values: np.ndarray,
    *,
    number: int = 1,
    west: float = 230.005,
    north: float = 54.995,
    step: float = 0.01,
) -> Path:
    """Write one field as MRMS sends it: rows from north to south, steps of 0.1, packed with gzip."""
    rows, columns = values.shape
    handle = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    try:
        for key, value in (
            ("discipline", 209),
            ("parameterCategory", 6),
            ("parameterNumber", number),
            ("Ni", columns),
            ("Nj", rows),
            ("latitudeOfFirstGridPointInDegrees", north),
            ("latitudeOfLastGridPointInDegrees", north - (rows - 1) * step),
            ("longitudeOfFirstGridPointInDegrees", west),
            ("longitudeOfLastGridPointInDegrees", west + (columns - 1) * step),
            ("iDirectionIncrementInDegrees", step),
            ("jDirectionIncrementInDegrees", step),
            ("jScansPositively", 0),
            ("dataDate", int(f"{time:%Y%m%d}")),
            ("dataTime", int(f"{time:%H%M}")),
            ("packingType", "grid_simple"),
            ("decimalScaleFactor", 1),
            ("bitsPerValue", 16),
        ):
            eccodes.codes_set(handle, key, value)
        eccodes.codes_set_values(handle, values.astype(np.float64).ravel())
        message = eccodes.codes_get_message(handle)
    finally:
        eccodes.codes_release(handle)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(message))
    return path


def grib2_name(root: Path, time: datetime, product: str = "PrecipRate_00.00") -> Path:
    return root / "CONUS" / product / f"{time:%Y%m%d}" / f"MRMS_{product}_{time:%Y%m%d-%H%M%S}.grib2.gz"


def write_aorc(
    root: Path,
    year: int,
    values: np.ndarray,
    *,
    first_hour: int = 0,
    attrs: dict[str, Any] | None = None,
) -> list[Path]:
    """Write a yearly store as AORC has it: rows from south to north, whole numbers, parts of 4 x 4 cells.

    ``values`` are the numbers of the file on time, latitude, longitude, for the hours from hour
    ``first_hour`` of the year. Returns the files of the store.
    """
    hours, rows, columns = values.shape
    folder = root / f"{year}.zarr"
    group = zarr.open_group(folder, mode="w", zarr_format=2)
    start = (datetime(year, 1, 1) - datetime(1970, 1, 1)).total_seconds() + 3600 * first_hour
    for name, data in (
        ("time", start + 3600.0 * np.arange(hours)),
        ("latitude", 20 + 0.008333 * np.arange(rows)),
        ("longitude", -130 + 0.008333 * np.arange(columns)),
    ):
        array = group.create_array(name, shape=data.shape, dtype=data.dtype, chunks=data.shape, fill_value=-32767.0)
        array[:] = data
        array.attrs["_ARRAY_DIMENSIONS"] = [name]
        if name == "time":
            array.attrs["units"] = "seconds since 1970-01-01"
    rain = group.create_array("APCP_surface", shape=values.shape, dtype="<i2", chunks=(hours, 4, 4), fill_value=-32767)
    rain[:] = values
    rain.attrs.update(
        {
            "_ARRAY_DIMENSIONS": ["time", "latitude", "longitude"],
            "units": "kg/m^2",
            "scale_factor": 0.10000000149011612,
            "missing_value": -32767,
        }
        | (attrs or {})
    )
    zarr.consolidate_metadata(folder, zarr_format=2)
    return sorted(path for path in folder.rglob("*") if path.is_file())


def _facts(root: Path, path: Path, days: tuple[str, ...]) -> RetrievedFile:
    data = path.read_bytes()
    relative = path.relative_to(root).as_posix()
    return RetrievedFile(
        name=relative,
        address=f"https://example.invalid/{relative}",
        retrieved_at="2026-12-29T20:00:00Z",
        length=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        mark=None,
        days=days,
        area="all",
        path=relative,
    )


def input_files(root: Path, paths: list[Path]) -> list[InputFile]:
    """The files as ``open_input`` hands them to a reader."""
    return [InputFile(facts=_facts(root, path, ("2024-01-01",)), path=path) for path in paths]


def reader_of(setup: Setup, dataset: str):
    """The reader of the format of a dataset, as a function of the files alone."""
    description = setup.description(dataset)
    module = {"grib2": grib2, "zarr": zarr_reader}[description.format]
    return partial(module.read, description=description, quantity=description.quantity, grid=setup.grid(dataset))


def opened(
    setup: Setup,
    dataset: str,
    root: Path,
    paths: list[Path],
    rectangle: tuple[float, float, float, float] | None = None,
) -> Input:
    """Record ``paths`` under ``root`` and open them with ``open_input`` and the reader of the dataset."""
    day = "2024-01-01"
    entry = RetrievalRecord(
        archive=dataset,
        unit="u1",
        claim=1,
        run="run-a",
        job="job-a",
        kept=True,
        previous=None,
        files=tuple(_facts(root, path, (day,)) for path in paths),
    )
    append(root, dataset, entry, 1)
    description = InputDescription(store="raw", archive=dataset, records=(1,), days=(day,), rectangle=rectangle)
    return open_input(description, stores={"raw": root}, reader=reader_of(setup, dataset))
