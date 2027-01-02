"""One product from a request and its records, on small files in the form of the sources.

``World`` is a small registry, a raw store with its records, and the listing and plan that name
its files; the tests of the command and of interrupted runs use it too.
"""

from __future__ import annotations

import json
import shutil
import sys
import types
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from importlib.util import spec_from_loader
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import xarray as xr
import yaml

from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, append, history
from hydro_fetch.failures import ConfigurationError, RetrievalError
from hydro_fetch.normalization import normalize as normalize_module
from hydro_fetch.normalization import sources
from hydro_fetch.normalization.normalize import Made, inputs_for, normalize
from hydro_fetch.product import options
from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.emit import RunContext
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID, SIDECAR_SUFFIX
from hydro_fetch.query.request import Request, resolve_request
from hydro_fetch.query.span import CoverageFile, CoverageListing, DayState
from hydro_fetch.query.verdict import input_need, judge
from tests.normalization import made_up
from tests.query.test_request import fetch, project

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAY = timedelta(days=1)
RUN = RunContext("code-a", "config-a", {"run_id": "run-a"})
QUANTITY = {"mrms_v12": "rainfall_rate", "mrms_pass2_1hr": "rainfall", "aorc": "rainfall"}
TIMESTEP = {"mrms_v12": "PT2M", "mrms_pass2_1hr": "PT1H", "aorc": "PT1H"}


def field(dataset: str, moment: datetime, shift: float = 0.0) -> np.ndarray:
    """Values in steps of 0.1 with a code, different in every cell and hour."""
    cells = np.arange(made_up.ROWS * made_up.COLUMNS).reshape(made_up.ROWS, made_up.COLUMNS)
    values = np.round(cells * 0.1 + moment.hour + shift, 1)
    values[0, 0] = -3 if dataset != "aorc" else values[0, 0]
    return values


def _facts(root: Path, path: Path, days: tuple[str, ...], mark: str | None = "v1") -> RetrievedFile:
    made = made_up.input_files(root, [path])[0].facts
    return RetrievedFile(**{**made.__dict__, "days": days, "mark": mark})


class World:
    """A small registry, a raw store and what a look-up of it would list."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch, **entries: Any) -> None:
        self.folder = folder
        self.setup = made_up.small(folder / "setup", **entries)
        self.root = folder / "raw"
        monkeypatch.setattr(options, "REGISTRY_PATH", folder / "setup" / "options.yaml")
        monkeypatch.setattr(sources, "_FOLDER", self.setup.folder)
        self.units: dict[str, list[RetrievedFile]] = {}
        self.plan: dict[str, Any] = {"units": []}

    def publish(
        self, dataset: str, unit: str, paths: list[Path], days: tuple[str, ...], mark: str | None = "v1"
    ) -> None:
        """Record the files of one unit and list it in the plan."""
        files = [_facts(self.root, path, days, mark) for path in paths]
        entry = RetrievalRecord(
            archive=dataset, unit=unit, claim=1, run="run-a", job="job", kept=True, previous=None, files=tuple(files)
        )
        append(self.root, dataset, entry, len(history(self.root, dataset)) + 1)
        self.units[unit] = files
        self.plan["units"] = [item for item in self.plan["units"] if item["unit"] != unit]
        listed = [{"name": item.name, "days": list(item.days), "area": item.area} for item in files]
        self.plan["units"].append({"unit": unit, "dataset": dataset, "files": listed})

    def grib(
        self,
        dataset: str,
        day: date,
        hours: tuple[tuple[int, int], ...],
        *,
        shift: float = 0.0,
        mark: str | None = "v1",
        changed: Mapping[tuple[int, int], np.ndarray] | None = None,
    ) -> None:
        """Write and record one day of MRMS with a file for each hour and minute of ``hours``."""
        product, number = ("PrecipRate_00.00", 1) if dataset == "mrms_v12" else ("MultiSensor_QPE_01H_Pass2_00.00", 37)
        paths = []
        for hour, minute in hours:
            moment = datetime(day.year, day.month, day.day, hour, minute)
            found = (changed or {}).get((hour, minute), field(dataset, moment, shift))
            name = made_up.grib2_name(self.root, moment, product)
            paths.append(made_up.write_grib2(name, moment, found, number=number))
        self.publish(dataset, f"{dataset}-{day:%Y%m%d}", paths, (day.isoformat(),), mark)

    def aorc(self, year: int, first: date, days: int, shift: float = 0.0) -> None:
        """Write and record one yearly store that holds whole days from ``first``."""
        hours = np.arange(days * 24)
        cells = np.arange(made_up.ROWS * made_up.COLUMNS).reshape(made_up.ROWS, made_up.COLUMNS)
        numbers = (cells[None] + hours[:, None, None] % 24 * 10 + int(shift * 10)).astype("<i2")
        first_hour = (first - date(year, 1, 1)).days * 24
        paths = made_up.write_aorc(self.root, year, numbers, first_hour=first_hour)
        self.publish("aorc", f"aorc-{year}", paths, tuple((first + DAY * n).isoformat() for n in range(days)))

    def listing(
        self, dataset: str, first: date, last: date, *, missing: tuple[date, ...] = (), station: str | None = None
    ) -> CoverageListing:
        """Every day published except ``missing``, with the recorded files."""
        area = "all" if station is None else f"station {station}"
        files = [
            CoverageFile(
                name=item.name, days=[date.fromisoformat(d) for d in item.days], area=item.area, mark=item.mark
            )
            for unit in self.units.values()
            for item in unit
            if item.name.startswith(self.prefix(dataset, station)) and item.area == area
        ]
        span = [first + DAY * n for n in range((last - first).days + 1)]
        return CoverageListing(
            dataset=dataset,
            station=station,
            first=first,
            last=last,
            looked_up_at=datetime(2025, 1, 1, tzinfo=UTC),
            days={day: DayState.not_published if day in missing else DayState.published for day in span},
            files=files,
        )

    def prefix(self, dataset: str, station: str | None) -> str:
        if station is not None:
            return f"{station}/"
        return {"mrms_v12": "CONUS/PrecipRate", "mrms_pass2_1hr": "CONUS/MultiSensor", "aorc": ""}[dataset]

    def request(
        self,
        dataset: str,
        first: date,
        last: date,
        *listings: CoverageListing,
        lost: tuple[date, ...] = (),
        extent: str = "full_domain",
        products: Mapping[str, Any] | None = None,
        name: str = "project",
        **changes: Any,
    ) -> Request:
        entry = {
            "quantity": QUANTITY.get(dataset),
            "datasets": [dataset],
            "class": "grid",
            "timestep": TIMESTEP.get(dataset),
            "steps": [],
        }
        if lost:
            changes["lost_days"] = [{"dataset": dataset, "day": day.isoformat()} for day in lost]
        data = fetch(
            extent=extent,
            location={"points": "gages.geojson", "buffer": {"distance": 1, "unit": "km"}},
            time={"first": first.isoformat(), "last": last.isoformat()},
            products=products or {"rain": entry},
            **changes,
        )
        loaded = project(self.folder / name, data, self.setup.registry, points=((-129.95, 54.96),))
        return resolve_request(loaded, listings, registry=self.setup.registry)

    def make(
        self,
        request: Request,
        days: list[date],
        target: Path,
        *,
        label: str = "rain",
        format: str = "zarr",
        **kwargs: Any,
    ) -> Made:
        source = inputs_for(request, label, days, plan=self.plan, root=self.root, store="raw")
        return normalize(
            request,
            label,
            days,
            target,
            source=source,
            stores={"raw": self.root},
            format=format,
            run_context=RUN,
            **kwargs,
        )


def root_of(path: Path) -> dict[str, Any]:
    document = json.loads(Path(f"{path}{SIDECAR_SUFFIX}").read_text(encoding="utf-8"))
    return next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)


def read(path: Path) -> xr.Dataset:
    with open_artifact(path) as data:
        return data.load()


def snapshot(path: Path) -> dict[str, tuple[bytes, int]]:
    """The bytes and time of every file of a product and its record."""
    found = [path, *path.rglob("*"), Path(f"{path}{SIDECAR_SUFFIX}")]
    return {str(item): (item.read_bytes(), item.stat().st_mtime_ns) for item in found if item.is_file()}


NEW_YEAR = date(2023, 12, 31), date(2024, 1, 1)


@pytest.mark.parametrize(
    ("case", "present"),
    [("published", True), ("lost", True), ("lost_not_published_with_file", True), ("lost_without_a_file", False)],
)
def test_the_last_hour_of_a_year_comes_from_the_next_store(tmp_path, monkeypatch, case, present):
    world = World(tmp_path, monkeypatch)
    last_day, next_day = NEW_YEAR
    world.aorc(2023, last_day, 1)
    if case != "lost_without_a_file":
        world.aorc(2024, next_day, 1)
    unpublished = (next_day,) if case.startswith("lost_not") or case == "lost_without_a_file" else ()
    listing = world.listing("aorc", date(2023, 12, 25), date(2024, 1, 5), missing=unpublished)
    request = world.request("aorc", last_day, last_day, listing, lost=() if case == "published" else (next_day,))

    world.make(request, [last_day], tmp_path / "out" / "a.zarr")

    data = read(tmp_path / "out" / "a.zarr")
    assert data.time.values[0] == np.datetime64("2023-12-31T01:00")
    assert data.time.values[-1] == np.datetime64("2024-01-01T00:00")
    assert bool(data.source_has_time.values[-1]) is present
    assert bool(np.isfinite(data.rainfall.values[-1]).any()) is present
    assert json.loads(root_of(tmp_path / "out" / "a.zarr")["time_stamp_position"]) == "interval_end"


def test_a_day_has_the_same_values_alone_among_others_from_a_cut_and_in_other_blocks(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    days = [date(2024, 1, n) for n in (1, 2, 3)]
    for day in days:
        world.grib("mrms_v12", day, ((0, 0), (12, 0), (23, 58)))
    listing = world.listing("mrms_v12", days[0], days[-1])
    full = world.request("mrms_v12", days[0], days[-1], listing)
    cut = world.request("mrms_v12", days[0], days[-1], listing, extent="rectangle", name="cut")
    world.make(full, [days[1]], tmp_path / "one.zarr")
    world.make(full, days, tmp_path / "three.zarr")
    world.make(cut, [days[1]], tmp_path / "cut.zarr")
    monkeypatch.setattr(normalize_module, "_BLOCKS", {"time": 7, "latitude": 3, "longitude": 5})
    world.make(full, [days[1]], tmp_path / "blocks.nc", format="netcdf")

    one = read(tmp_path / "one.zarr").rainfall_rate
    three = read(tmp_path / "three.zarr").rainfall_rate.sel(time=one.time)
    small = read(tmp_path / "cut.zarr").rainfall_rate
    np.testing.assert_array_equal(one.values, three.values)
    np.testing.assert_array_equal(one.values, read(tmp_path / "blocks.nc").rainfall_rate.values)
    assert small.sizes["latitude"] < made_up.ROWS and small.sizes["longitude"] < made_up.COLUMNS
    np.testing.assert_array_equal(small.values, one.sel(latitude=small.latitude, longitude=small.longitude).values)
    assert np.isfinite(small.values).any()


def test_the_product_alone_states_its_facts_and_what_is_written_is_not_worked_out_before(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    day, lost = date(2024, 1, 1), date(2024, 1, 2)
    world.grib("mrms_v12", day, ((0, 0), (0, 4)))
    listing = world.listing("mrms_v12", day, lost)
    request = world.request("mrms_v12", day, lost, listing, lost=(lost,))
    received = []
    emit = normalize_module.emit
    monkeypatch.setattr(
        normalize_module, "emit", lambda artifact, **kwargs: received.append(artifact) or emit(artifact, **kwargs)
    )

    world.make(request, [day, lost], tmp_path / "p.zarr")

    assert received[0].data.rainfall_rate.chunks is not None
    fields = root_of(tmp_path / "p.zarr")
    assert {name: json.loads(fields[name]) for name in ("units", "timestep", "timezone", "time_stamp_position")} == {
        "units": "mm/h",
        "timestep": "PT2M",
        "timezone": "UTC",
        "time_stamp_position": "instantaneous",
    }
    assert json.loads(fields["lost_days"]) == [{"dataset": "mrms_v12", "day": "2024-01-02"}]
    assert len(json.loads(fields["source_files"])[0]["files"]) == 2
    data = read(tmp_path / "p.zarr")
    assert [name for name in data.data_vars if not name.startswith("hf_")] == ["rainfall_rate"]
    assert "source_has_time" in data.coords and "source_file" not in data.variables
    assert data.sizes["time"] == 2 * 720 and int(data.source_has_time.sum()) == 2
    (source,) = json.loads(fields["source_list"])
    assert source["key"] == SourceEntry("mrms_v12", "12", "observed").key
    assert source["final"]["variables"] == ["rainfall_rate"]


def test_a_finished_product_is_kept_only_when_it_is_the_same(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    day, other = date(2024, 1, 1), date(2024, 1, 2)
    hours = ((0, 0), (12, 0))
    world.grib("mrms_v12", day, hours)
    world.grib("mrms_v12", other, hours)
    listing = world.listing("mrms_v12", day, other)
    request = world.request("mrms_v12", day, other, listing)
    target = tmp_path / "p.nc"
    assert world.make(request, [day], target, format="netcdf") == Made(target, "made")
    before = snapshot(target)
    sidecar = Path(f"{target}{SIDECAR_SUFFIX}")
    written = sidecar.read_text(encoding="utf-8")

    def refused(found: Request, difference: str) -> None:
        with pytest.raises(ConfigurationError, match=difference) as caught:
            world.make(found, [day], target, format="netcdf")
        assert caught.value.exit_status == 1
        assert target.read_bytes() == before[str(target)][0]

    def with_versions(labels: list[str | None]) -> None:
        document = json.loads(written)
        root = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
        root["value_versions"] = json.dumps(
            {"options": [], "shared": {"labels": labels}}, sort_keys=True, separators=(",", ":")
        )
        sidecar.write_text(json.dumps(document), encoding="utf-8")

    # With the same marks, without marks and with another mark: kept, and no byte is touched.
    assert world.make(request, [day], target, format="netcdf") == Made(target, "kept")
    unit = f"mrms_v12-{day:%Y%m%d}"
    # The same files again: writing them anew could change the bytes of their packing.
    paths = [world.root / item.path for item in world.units[unit]]
    for mark in (None, "another"):
        world.publish("mrms_v12", unit, paths, (day.isoformat(),), mark)
        assert world.make(request, [day], target, format="netcdf") == Made(target, "kept")
    assert snapshot(target) == before

    refused(world.request("mrms_v12", day, other, listing, extent="rectangle", name="cut"), "requested_span")
    document = json.loads(written)
    root = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
    root["conforms_to"] = json.dumps(f"{PROFILE_URI}/3.2")
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    refused(request, "conforms_to")
    for labels in (["0"], [None]):
        with_versions(labels)
        refused(request, "value_versions")
    sidecar.write_text(written, encoding="utf-8")
    before = snapshot(target)
    world.grib("mrms_v12", day, hours, shift=1.0)
    refused(request, "source file CONUS")

    assert world.make(request, [day], target, format="netcdf", replace=True) == Made(target, "made")
    assert target.read_bytes() != before[str(target)][0]
    aside = tmp_path / ".hydro-fetch" / "p.nc" / "aside" / "1" / "p.nc"
    assert aside.read_bytes() == before[str(target)][0]


@pytest.mark.parametrize(
    ("case", "error", "status"),
    [
        ("no_file", RetrievalError, 2),
        ("raw_file_gone", RetrievalError, 2),
        ("no_description", ConfigurationError, 1),
        ("steps", ConfigurationError, 1),
        ("time_step", ConfigurationError, 1),
    ],
)
def test_what_cannot_be_made_is_refused_before_a_file_is_opened(tmp_path, monkeypatch, case, error, status):
    world = World(tmp_path, monkeypatch)
    day, unpublished = date(2024, 1, 1), date(2024, 1, 2)
    world.grib("mrms_v12", day, ((0, 0),))
    listing = world.listing("mrms_v12", day, unpublished)
    request = world.request("mrms_v12", day, unpublished, listing)
    days = [day]
    document = json.loads(json.dumps(request.document))
    entry = document["products"]["entries"]["rain"]
    if case == "no_file":
        days = [day, unpublished]
    elif case == "raw_file_gone":
        (world.root / world.units["mrms_v12-20240101"][0].path).unlink()
    elif case == "no_description":
        (world.setup.folder / "mrms_v12.yaml").unlink()
    elif case == "steps":
        entry["steps"] = [{"decision": "duplicate_records", "option": "refuse", "settings": {}, "inputs": {}}]
    else:
        entry["timestep"] = "PT1H"
    monkeypatch.setattr(normalize_module, "open_input", lambda *a, **k: pytest.fail("a file was opened"))
    changed = Request(document)

    with pytest.raises(error) as caught:
        source = inputs_for(request, "rain", days, plan=world.plan, root=world.root, store="raw")
        normalize(
            changed,
            "rain",
            days,
            tmp_path / "p.zarr",
            source=source,
            stores={"raw": world.root},
            format="zarr",
            run_context=RUN,
        )
    assert caught.value.exit_status == status
    assert not (tmp_path / "p.zarr").exists()


def held_days(world: World, request: Request, store: Path, label: str = "rain", need=None) -> tuple[str, ...]:
    verdict = judge(request, label, store, need=need, registry=world.setup.registry)
    assert verdict.missing == (), [
        (row.field, row.requested, row.stored) for row in verdict.table if row.matches is False
    ]
    return tuple(verdict.held)


@pytest.mark.parametrize("dataset", ["mrms_v12", "mrms_pass2_1hr", "aorc"])
def test_judge_holds_a_made_product_for_its_request(tmp_path, monkeypatch, dataset):
    world = World(tmp_path, monkeypatch)
    day, after = date(2024, 1, 1), date(2024, 1, 2)
    if dataset == "aorc":
        world.aorc(2024, day, 2)
    elif dataset == "mrms_v12":
        world.grib(dataset, day, ((0, 0), (0, 2)))
    else:
        world.grib(dataset, day, ((1, 0), (2, 0)))
        world.grib(dataset, after, ((0, 0),))
    listing = world.listing(dataset, date(2023, 12, 28), date(2024, 1, 5))
    request = world.request(dataset, day, day, listing)
    store = tmp_path / "out"

    world.make(request, [day], store / "p.zarr")

    assert held_days(world, request, store) == ("2024-01-01",)


def test_a_product_another_entry_reads_with_a_margin_has_the_wider_region(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    path = tmp_path / "setup" / "options.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    chosen = raw["decisions"]["duplicate_records"]["options"]
    chosen["margin"] = {**chosen["refuse"], "margins": {"input": {"cells": 2, "days_before": 0, "days_after": 0}}}
    wide = path.with_name("wide.yaml")
    wide.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", wide)
    world.setup = made_up.Setup(options.load_registry(wide), world.setup.folder)
    day = date(2024, 1, 1)
    world.grib("mrms_v12", day, ((0, 0),))
    listing = world.listing("mrms_v12", day, day)
    entry = {"quantity": "rainfall_rate", "datasets": ["mrms_v12"], "class": "grid", "timestep": "PT2M", "steps": []}
    reader = {
        "quantity": "rainfall_rate",
        "input": "rain",
        "class": "grid",
        "timestep": "PT2M",
        "steps": [{"decision": "duplicate_records", "option": "margin", "settings": {}}],
    }
    request = world.request(
        "mrms_v12", day, day, listing, extent="rectangle", products={"rain": entry, "wider": reader}
    )
    need = input_need(request, "rain")
    assert need is not None
    store = tmp_path / "out"

    world.make(request, [day], store / "p.zarr")

    assert held_days(world, request, store, need=need) == ("2024-01-01",)
    assert held_days(world, request, store) == ("2024-01-01",)
    own = world.request("mrms_v12", day, day, listing, extent="rectangle", products={"rain": entry}, name="own")
    world.make(own, [day], tmp_path / "own" / "p.zarr")
    assert read(store / "p.zarr").sizes["longitude"] > read(tmp_path / "own" / "p.zarr").sizes["longitude"]


def _series_reader(stations: tuple[str, ...]) -> types.ModuleType:
    """A reader of made-up series: one file for each station, one number to each line."""
    name = "hydro_fetch.normalization.readers.made_series"
    module = types.ModuleType(name)
    module.__spec__ = spec_from_loader(name, loader=None)
    module.FIELD, module.REQUIRED = {}, ()

    def read(files, description, quantity, grid):
        columns = {item.facts.name.split("/")[0]: item for item in files}
        numbers = np.stack([np.loadtxt(columns[station].path) for station in stations], axis=1)
        named = np.array([[columns[station].facts.name for station in stations]] * len(numbers))
        return xr.Dataset(
            {"number": (("time", "feature"), numbers)},
            coords={
                "time": np.datetime64("2024-01-01T00", "ns") + np.arange(len(numbers)) * np.timedelta64(1, "h"),
                "feature": list(stations),
                "source_file": (("time", "feature"), named),
            },
        )

    module.read = read
    return module


def test_a_made_up_series_at_two_stations_goes_through_the_same_steps(tmp_path, monkeypatch):
    dataset = {
        "text": "A made-up series of water levels.",
        "state": "supported",
        "quantities": {"water_surface_elevation": {"kind": "level", "time": "instant"}},
        "classes": ["time_series"],
        "axes": ["valid_time", "horizontal"],
        "arose": "observed",
        "version": "1",
        "first_day": "2024-01-01",
        "grid": "none",
        "full_domain": {
            "crs": "EPSG:4326",
            "geometry": {"type": "Polygon", "coordinates": [[[-77, 36], [-75, 36], [-75, 38], [-77, 38], [-77, 36]]]},
        },
    }
    world = World(tmp_path, monkeypatch, made_series=dataset)
    stations = ("1", "2")
    description = yaml.safe_load((world.setup.folder / "aorc.yaml").read_text(encoding="utf-8"))
    description |= {
        "format": "made_series",
        "quantity": "water_surface_elevation",
        "field": {},
        "unit": "ft",
        "to_registered": 0.3048,
        "packed": None,
        "step": None,
        "codes": {},
        "timestep": "PT1H",
        "time_stamp_position": "instantaneous",
        "grid": None,
    }
    (world.setup.folder / "made_series.yaml").write_text(yaml.safe_dump(description), encoding="utf-8")
    monkeypatch.setitem(sys.modules, "hydro_fetch.normalization.readers.made_series", _series_reader(stations))
    day = date(2024, 1, 1)
    listings = []
    for station in stations:
        path = world.root / station / "levels.txt"
        path.parent.mkdir(parents=True)
        np.savetxt(path, -np.arange(24.0) * float(station))
        facts = _facts(world.root, path, (day.isoformat(),))
        facts = RetrievedFile(**{**facts.__dict__, "area": f"station {station}"})
        record = RetrievalRecord(
            archive="made_series",
            unit=f"made_series-{station}",
            claim=1,
            run="run-a",
            job="job",
            kept=True,
            previous=None,
            files=(facts,),
        )
        append(world.root, "made_series", record, int(station))
        world.units[record.unit] = [facts]
        world.plan["units"].append(
            {"unit": record.unit, "dataset": "made_series", "files": [{"days": [day.isoformat()], "area": facts.area}]}
        )
        listings.append(world.listing("made_series", day, day, station=station))
    entry = {
        "quantity": "water_surface_elevation",
        "datasets": ["made_series"],
        "class": "time_series",
        "timestep": "PT1H",
        "steps": [],
        "stations": [{"agency": "noaa_coops", "id": station} for station in stations],
        "datum": "NAVD",
    }
    request = world.request("made_series", day, day, *listings, products={"water": entry})
    store = tmp_path / "out"

    world.make(request, [day], store / "s.nc", label="water", format="netcdf")

    data = read(store / "s.nc")
    np.testing.assert_allclose(
        data.water_surface_elevation.sel(feature="2").values, -np.arange(24) * 2 * 0.3048, rtol=1e-6
    )
    fields = root_of(store / "s.nc")
    assert json.loads(fields["feature_id"]) == ["1", "2"]
    assert json.loads(fields["feature_authority"]) == "noaa_coops"
    assert json.loads(fields["datum"]) == "NAVD"
    assert held_days(world, request, store, label="water") == ("2024-01-01",)
    assert world.make(request, [day], store / "s.nc", label="water", format="netcdf").state == "kept"
    shutil.rmtree(world.root / "1")
    shutil.rmtree(world.root / "2")
    assert world.make(request, [day], store / "s.nc", label="water", format="netcdf").state == "kept"
