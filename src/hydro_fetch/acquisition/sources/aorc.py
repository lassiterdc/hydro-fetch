"""AORC version 1.1 rainfall from the public Amazon bucket ``noaa-nws-aorc-v1-1-1km``.

The bucket holds one zarr store of format 2 for each year, ``{year}.zarr``. A part of the rainfall
is one file, ``APCP_surface/{time}.{row}.{column}``; rows run from south to north. Hourly stamps
end their hour, so the stamp 00:00 of 1 January stands in the store of the new year.

The look-up reads ``.zmetadata`` of each year and keeps the shape of the parts, the first hour, the
number of hours and the keys of the descriptions and coordinates. The parts a request needs are
worked out from these facts and the registered grid, never from the listing and never from the
coordinates in the files, which differ from the grid. Each year has one unit for its descriptions
and coordinates and one for each division of time.
"""

from __future__ import annotations

import json
import math
import re
import tempfile
import time
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any

from hydro_fetch.acquisition.source import Adapter, Answer, Asked, Found, FoundFile
from hydro_fetch.failures import RetrievalError
from hydro_fetch.markers import replaces
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import load_registry

_BUCKET = "noaa-nws-aorc-v1-1-1km"
_REGION = "us-east-1"
_VARIABLE = "APCP_surface"
_COORDINATES = ("latitude", "longitude", "time")
_DESCRIPTIONS = (".zattrs", ".zgroup", ".zmetadata")
_PART = re.compile(rf"(\d{{4}})\.zarr/{_VARIABLE}/(\d+)\.\d+\.\d+")


def _year_facts(document: Mapping[str, Any]) -> dict[str, Any]:
    """Take from the consolidated description of a year what names its files."""
    metadata = document["metadata"]
    first = datetime.strptime(metadata["time/.zattrs"]["reference_date"], "%Y.%m.%d %H:%M:%S UTC")
    coordinates = list(_DESCRIPTIONS)
    for name in _COORDINATES:
        array = metadata[f"{name}/.zarray"]
        count = math.ceil(array["shape"][0] / array["chunks"][0])
        coordinates += [f"{name}/{index}" for index in range(count)]
    rain = metadata[f"{_VARIABLE}/.zarray"]
    return {
        "divisions": rain["chunks"],
        "first_hour": first.isoformat(),
        "hours": rain["shape"][0],
        "coordinates": coordinates,
    }


def _hours(facts: Mapping[str, Any], day: date) -> range:
    """The positions in the store of a year of the hours of ``day``, as far as the store holds them."""
    start = datetime.combine(day, datetime.min.time()) - datetime.fromisoformat(facts["first_hour"])
    first = int(start.total_seconds()) // 3600
    return range(max(first, 0), min(first + 24, facts["hours"]))


def _divisions(hours: range, length: int) -> range:
    """The divisions of time the hours lie in."""
    return range(hours[0] // length, hours[-1] // length + 1) if hours else range(0)


def _days(facts: Mapping[str, Any], hours: range) -> tuple[date, ...]:
    """The days the hours at these positions of the store of a year lie in."""
    first_hour = datetime.fromisoformat(facts["first_hour"])
    first, last = ((first_hour + timedelta(hours=hours[index])).date() for index in (0, -1))
    return tuple(first + timedelta(days=offset) for offset in range((last - first).days + 1))


class Aorc(Adapter):
    """The hourly AORC rainfall, one store for each year."""

    dataset = "aorc"
    useful_requests = 4

    def make_source(self) -> Any:
        """Make the source of the public bucket."""
        from hydro_fetch.acquisition.transfer import S3Source

        return S3Source(_BUCKET, region=_REGION)

    @cached_property
    def _grid(self) -> Grid:
        grid = load_registry().datasets[self.dataset].grid
        assert grid is not None  # the registry states a grid for this dataset
        return grid

    def _cells(self, rectangle: tuple[float, float, float, float]) -> tuple[tuple[int, int], tuple[int, int]]:
        from hydro_fetch.acquisition.input import touched_cells

        return touched_cells(self._grid, rectangle)

    def _read_facts(self, listed: Any, asked: Asked) -> dict[str, Any]:
        from hydro_fetch.acquisition.transfer import Repetition, fetch_files

        with tempfile.TemporaryDirectory() as folder:
            (got,) = fetch_files(
                self.source(), [listed], folder, repetition=Repetition(), sleep=time.sleep, clock=asked.clock
            )
            return _year_facts(json.loads(Path(got.path).read_bytes()))

    def _area(self, row: int, column: int, divisions: list[int]) -> str:
        """The ground of one part as well-known text, on the edges the cut uses."""
        from hydro_fetch.acquisition.input import cell_bounds

        grid = self._grid
        _, height, width = divisions
        west, south, east, north = cell_bounds(
            grid,
            (column * width, min((column + 1) * width, grid.nx) - 1),
            (row * height, min((row + 1) * height, grid.ny) - 1),
        )
        return f"POLYGON (({west} {south}, {east} {south}, {east} {north}, {west} {north}, {west} {south}))"

    @replaces(
        "_old_code_to_refactor/hpc/d_download_AORC.sh:1-65",
        pair_id="aorc-year-files",
    )
    def look_up(self, asked: Asked) -> Answer:
        """List the descriptions, coordinates and parts of the days asked for."""
        rows = None if asked.rectangle is None else self._cells(asked.rectangle)[1]
        files: list[FoundFile] = []
        answered: set[date] = set()
        holds: set[date] = set()
        failed: list[tuple[str, str]] = []
        facts: dict[str, Any] = {}
        covered: list[str] = []  # the prefixes whose listing is complete
        listed_names: set[str] = set()

        def listing(prefix: str) -> list[Any]:
            found = list(self.source().list(prefix))
            covered.append(prefix)
            listed_names.update(item.name for item in found)
            return found

        for year in sorted({day.year for day in asked.days}):
            days = [day for day in asked.days if day.year == year]
            store = f"{year}.zarr/"
            call = f"{store}.z"
            try:
                descriptions = list(self.source().list(call))
                metadata = next((item for item in descriptions if item.name == f"{store}.zmetadata"), None)
                if metadata is None:  # there is no store of this year
                    covered.append(store)
                    answered.update(days)
                    continue
                known = self._read_facts(metadata, asked)
                held = {day: hours for day in days if (hours := _hours(known, day))}
                coordinates: list[Any] = []
                if held:
                    for name in _COORDINATES:
                        call = f"{store}{name}/"
                        coordinates += [item for item in listing(call) if item.name.rsplit("/", 1)[1].isdigit()]
            except (RetrievalError, ValueError, KeyError) as error:
                failed.append((call, str(error)))
                continue
            facts[str(year)] = known
            covered.append(f"{store}.z")
            listed_names.update(item.name for item in descriptions)

            length = known["divisions"][0]
            of_division: dict[int, list[date]] = {}
            for day, hours in held.items():
                for division in _divisions(hours, length):
                    of_division.setdefault(division, []).append(day)
            parts: list[tuple[int, list[Any]]] = []
            lost: set[date] = set()
            for division, within in sorted(of_division.items()):
                base = f"{store}{_VARIABLE}/{division}."
                if rows is None:
                    prefixes = [base]
                else:
                    size = known["divisions"][1]
                    prefixes = [f"{base}{row}." for row in range(rows[0] // size, rows[1] // size + 1)]
                found: list[Any] = []
                for call in prefixes:
                    try:
                        found += listing(call)
                    except RetrievalError as error:
                        failed.append((call, str(error)))
                        lost.update(within)
                parts.append((division, found))

            answered.update(day for day in days if day not in lost)
            holds.update(day for day, hours in held.items() if len(hours) == 24 and day not in lost)
            # The days of a file are those it holds, whatever was asked: ``query`` knows a held file by
            # them, so a longer look-up must give an unchanged file the same days.
            if held:
                every = _days(known, range(known["hours"]))
                wanted = {f"{store}{key}" for key in known["coordinates"]}
                files += [
                    FoundFile(item.name, item.address, every, "all", item.mark, length=item.length)
                    for item in (*descriptions, *coordinates)
                    if item.name in wanted
                ]
            for division, found in parts:
                within = _days(known, range(division * length, min((division + 1) * length, known["hours"])))
                for item in found:
                    if _PART.fullmatch(item.name):
                        _, row, column = item.name.rsplit("/", 1)[1].split(".")
                        area = self._area(int(row), int(column), known["divisions"])
                        files.append(FoundFile(item.name, item.address, within, area, item.mark, length=item.length))

        gone = tuple(name for name in asked.recorded if name not in listed_names and name.startswith(tuple(covered)))
        return Answer(tuple(files), frozenset(answered), frozenset(holds), gone, tuple(failed), facts={"years": facts})

    def needed(self, reads: Any, found: Found) -> set[str]:
        """Return the descriptions, coordinates and parts of the days to read over the region.

        A needed file that is not listed, or a day no store holds whole, raises ``RetrievalError``.
        """
        from shapely.geometry import shape

        from hydro_fetch.query.region import carry

        grid = self._grid
        area = reads.region
        columns, rows = self._cells(carry(shape(area["geometry"]), area["crs"], grid).bounds)
        years = (found.facts or {}).get("years", {})
        names: set[str] = set()
        for day in reads.days:
            known = years.get(str(day.year))
            hours = _hours(known, day) if known else range(0)
            if len(hours) != 24:
                raise RetrievalError(f"{self.dataset}: the store {day.year}.zarr does not hold all of {day}")
            store = f"{day.year}.zarr/"
            names.update(f"{store}{key}" for key in known["coordinates"])
            length, height, width = known["divisions"]
            names.update(
                f"{store}{_VARIABLE}/{division}.{row}.{column}"
                for division in _divisions(hours, length)
                for row in range(rows[0] // height, rows[1] // height + 1)
                for column in range(columns[0] // width, columns[1] // width + 1)
            )
        absent = sorted(names - {item.name for item in found.files})
        if absent:
            raise RetrievalError(f"{self.dataset}: needed files are not listed: {', '.join(absent)}")
        return names

    def unit_of(self, file: FoundFile) -> str:
        """Name the division of time of a part, or the grid unit of its year."""
        part = _PART.fullmatch(file.name)
        if part:
            return f"{self.dataset}-{part[1]}-{int(part[2]):03d}"
        return f"{self.dataset}-{file.name.partition('.')[0]}-grid"


ADAPTERS = (Aorc,)
