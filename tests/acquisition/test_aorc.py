"""The AORC adapter on a small store with the shape of the real one: parts, days, units and reading back.

The store has the real grid, the real sizes of a part in space and the real keys, and coordinates
that differ from the grid as those of AORC do. Its divisions of time hold 48 hours in place of 144.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import xarray as xr
import zarr

from hydro_fetch.acquisition.checked_store import CheckedStore
from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.input import InputDescription, open_input, touched_cells
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.plan import make_plan
from hydro_fetch.acquisition.records import SourceChanged
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.acquisition.transfer import LocalSource
from hydro_fetch.failures import RetrievalError
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import resolve_request
from hydro_fetch.query.span import DayState
from tests.query.test_request import entry, fetch, project

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DIVISION, ROWS, COLUMNS = 48, 128, 256
ROW = 14  # the row of parts that holds 35 degrees north
AT = (-90.0, 35.0)  # column 18
BESIDE = (-87.9, 35.0)  # column 19
PART = f"APCP_surface/{{}}.{ROW}.{{}}"
GRID = {"latitude": 20 + np.arange(4201) / 120, "longitude": -130 + np.arange(8401) / 120}
# As the files write them: a step cut to six places, so the far cells stand a third of a cell off.
IN_FILES = {"latitude": 20 + np.arange(4201) * 0.008333, "longitude": -130 + np.arange(8401) * 0.008333}


def write_year(source: Path, year: int, first: datetime, hours: int) -> None:
    """Write the store of a year with the parts of columns 17 to 19; rain is the hour of the year in tenths."""
    path = source / f"{year}.zarr"
    group = zarr.open_group(path, mode="w", zarr_format=2)
    for name, values in IN_FILES.items():
        array = group.create_array(name, shape=values.shape, chunks=values.shape, dtype="<f8")
        array[:] = values
        array.attrs["_ARRAY_DIMENSIONS"] = [name]
    start = int(first.replace(tzinfo=UTC).timestamp())
    stamps = group.create_array("time", shape=(hours,), chunks=(DIVISION,), dtype="<f8")
    stamps[:] = start + 3600.0 * np.arange(hours)
    stamps.attrs.update(
        _ARRAY_DIMENSIONS=["time"],
        units="seconds since 1970-01-01",
        reference_date=first.strftime("%Y.%m.%d %H:%M:%S UTC"),
    )
    rain = group.create_array(
        "APCP_surface", shape=(hours, 4201, 8401), chunks=(DIVISION, ROWS, COLUMNS), dtype="<i2", fill_value=-32767
    )
    rain.attrs.update(_ARRAY_DIMENSIONS=["time", "latitude", "longitude"], scale_factor=0.1)
    values = (np.arange(hours) % 30000)[:, None, None]
    rain[:, ROW * ROWS : (ROW + 1) * ROWS, 17 * COLUMNS : 20 * COLUMNS] = np.broadcast_to(
        values, (hours, ROWS, 3 * COLUMNS)
    )
    zarr.consolidate_metadata(path, zarr_format=2)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Four days at the end of 2024 and two days of 2025."""
    write_year(tmp_path / "source", 2024, datetime(2024, 12, 28), 96)
    write_year(tmp_path / "source", 2025, datetime(2025, 1, 1), 48)
    return tmp_path / "source"


class Flow:
    """Look up, resolve and plan one project of AORC over a point."""

    def __init__(self, tmp_path: Path, source: Path, *, point=AT, name: str = "a", accepted=(), last="2025-01-01"):
        self.root = tmp_path / "raw"
        self.adapter = adapter_for("aorc", source=LocalSource(source))
        step = 5 / 120
        rectangle = (point[0] - step, point[1] - step, point[0] + step, point[1] + step)
        self.listing, self.found = look_up(
            self.adapter,
            date(2024, 12, 28),
            date.fromisoformat(last),
            root=self.root,
            run=name,
            folder=tmp_path / name,
            now=datetime(2027, 1, 1, tzinfo=UTC),
            rectangle=rectangle,
            accepted=accepted,
        )
        registry = load_registry()
        wanted = entry(datasets=["aorc"], quantity="rainfall")
        data = fetch(time={"first": "2024-12-28", "last": "2024-12-31"}, products={"rain": wanted})
        folder = tmp_path / f"project-{name}"
        self.request = resolve_request(
            project(folder, data, registry, points=(point,)), [self.listing], registry=registry
        )

    def plan(self, *days: date) -> dict:
        return make_plan(self.request, [self.found], {"rain": days}, adapter_of=lambda _: self.adapter)

    def retrieve(self, plan: dict, run: str) -> list:
        with claimed(self.root, run):
            return [
                retrieve_unit(self.adapter, unit, root=self.root, run=run, job="job", keep=True)
                for unit in plan["units"]
            ]


def names(plan: dict) -> set[str]:
    return {file["name"] for unit in plan["units"] for file in unit["files"]}


def parts(plan: dict) -> set[str]:
    return {name for name in names(plan) if "APCP" in name}


def open_rain(root: Path, plan: dict, records: list, rectangle) -> xr.DataArray:
    """Open the records as the reader of ``normalization`` would: checked stores and the registered grid."""
    planned = names(plan)
    days = tuple(sorted({day for unit in plan["units"] for day in unit["days"]}))

    def reader(files):
        paths = {item.facts.name: item.facts.path for item in files}
        years = []
        stores = sorted({name.partition("/")[0] for name in planned})
        for store in stores:
            prefix = f"{store}/"
            keys = [name.removeprefix(prefix) for name in planned if name.startswith(prefix)]
            held = {key: paths[prefix + key] for key in keys if prefix + key in paths}
            opened = xr.open_zarr(CheckedStore(root, keys, held), chunks=None, consolidated=True)
            rain = opened.assign_coords(GRID)["APCP_surface"]
            if len(stores) > 1:
                # Concatenating reads the values, so each year is narrowed to the days and cells first.
                rain = rain.sel(time=slice(days[0], days[-1]))
                columns, rows = touched_cells(load_registry().datasets["aorc"].grid, rectangle)
                rain = rain.isel(latitude=slice(rows[0], rows[1] + 1), longitude=slice(columns[0], columns[1] + 1))
            years.append(rain)
        data = years[0] if len(years) == 1 else xr.concat(years, dim="time")
        return data.rio.write_crs("EPSG:4326")

    numbers = range(1, len(records) + 1)
    description = InputDescription(store="raw", archive="aorc", records=tuple(numbers), days=days, rectangle=rectangle)
    return open_input(description, stores={"raw": root}, reader=reader).data


def test_planned_parts_are_those_the_cut_reads_and_a_zero_stays_zero(tmp_path: Path, source: Path):
    flow = Flow(tmp_path, source)
    plan = flow.plan(date(2024, 12, 28))

    assert parts(plan) == {f"2024.zarr/{PART.format(0, 18)}"}
    records = flow.retrieve(plan, "one")
    # The coordinates in the files would put the cells a third of a cell west of these.
    column, row = 4800, 1800
    rectangle = (GRID["longitude"][column] - 0.003, 35.0, GRID["longitude"][column + 1], 35.001)
    rain = open_rain(flow.root, plan, records, rectangle)
    assert rain.longitude.values.tolist() == GRID["longitude"][column : column + 2].tolist()
    assert rain.latitude.values.tolist() == [GRID["latitude"][row]]
    values = rain.isel(time=slice(2)).values
    assert values[0].tolist() == [[0.0, 0.0]]
    assert values[1].tolist() == [[pytest.approx(0.1), pytest.approx(0.1)]]


def test_the_last_day_of_a_year_plans_the_part_of_the_next_year(tmp_path: Path, source: Path):
    flow = Flow(tmp_path, source)
    plan = flow.plan(date(2024, 12, 31))

    assert parts(plan) == {f"2024.zarr/{PART.format(1, 18)}", f"2025.zarr/{PART.format(0, 18)}"}
    assert [unit["unit"] for unit in plan["units"]] == [
        "aorc-2024-001",
        "aorc-2024-grid",
        "aorc-2025-000",
        "aorc-2025-grid",
    ]
    rain = open_rain(flow.root, plan, flow.retrieve(plan, "one"), (-90.0, 35.0, -89.99, 35.01))
    assert rain.sel(time="2025-01-01T00:00").values.tolist() == [[0.0, 0.0], [0.0, 0.0]]


def test_a_day_the_store_does_not_hold_is_not_published(tmp_path: Path, source: Path):
    listing = Flow(tmp_path, source, last="2025-01-03").listing

    assert listing.days[date(2025, 1, 2)] is DayState.published
    assert listing.days[date(2025, 1, 3)] is DayState.not_published
    assert listing.days[date(2025, 1, 4)] is DayState.not_published


def test_days_of_one_division_share_its_unit_and_a_day_at_a_border_needs_two(tmp_path: Path, source: Path):
    flow = Flow(tmp_path, source)

    assert [unit["unit"] for unit in flow.plan(date(2024, 12, 28))["units"]] == ["aorc-2024-000", "aorc-2024-grid"]
    assert [unit["unit"] for unit in flow.plan(date(2024, 12, 29))["units"]] == [
        "aorc-2024-000",
        "aorc-2024-001",
        "aorc-2024-grid",
    ]


def test_a_neighbouring_region_adds_only_the_lacking_parts(tmp_path: Path, source: Path):
    first = Flow(tmp_path, source)
    first.retrieve(first.plan(date(2024, 12, 28)), "one")
    second = Flow(tmp_path, source, point=BESIDE, name="b")
    plan = second.plan(date(2024, 12, 28))
    fetched: list[str] = []
    local = second.adapter.source()
    attempt = local._attempt

    def recording(listed, part, **kwargs):
        fetched.append(listed.name)
        return attempt(listed, part, **kwargs)

    local._attempt = recording
    second.retrieve(plan, "two")

    assert fetched == [f"2024.zarr/{PART.format(0, 19)}"]


def test_an_absent_needed_part_stops_also_after_an_accepted_withdrawal(tmp_path: Path, source: Path):
    flow = Flow(tmp_path, source)
    flow.retrieve(flow.plan(date(2024, 12, 28)), "one")
    (source / "2024.zarr" / PART.format(0, 18)).unlink()

    with pytest.raises(SourceChanged) as changed:
        Flow(tmp_path, source, name="b")
    after = Flow(tmp_path, source, name="c", accepted=[changed.value.digest])

    with pytest.raises(RetrievalError, match=r"2024\.zarr/APCP_surface/0\.14\.18"):
        after.plan(date(2024, 12, 28))


def test_one_failed_listing_leaves_only_its_own_days_open(tmp_path: Path, source: Path):
    class Broken(LocalSource):
        def list(self, prefix="", **kwargs):
            if prefix.startswith("2024.zarr/APCP_surface/1."):
                raise RetrievalError("no answer")
            return super().list(prefix, **kwargs)

    listing, found = look_up(
        adapter_for("aorc", source=Broken(source)),
        date(2024, 12, 28),
        date(2024, 12, 31),
        root=tmp_path / "raw",
        run="one",
        folder=tmp_path / "out",
        now=datetime(2027, 1, 1, tzinfo=UTC),
        rectangle=(-90.01, 34.99, -89.99, 35.01),
    )

    states = listing.days
    open_days = {date(2024, 12, 30) + timedelta(days=offset) for offset in range(2)}
    assert {day for day, state in states.items() if state is DayState.unanswered} == open_days
    assert states[date(2025, 1, 1)] is DayState.published
    assert [call for call, _ in found.failed] == ["2024.zarr/APCP_surface/1.14."]
