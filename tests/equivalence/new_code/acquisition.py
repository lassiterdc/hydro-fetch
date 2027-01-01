"""Table of new code for the acquisition system.

Each entry takes the built inputs of one case and returns the named outputs of its item. The
adapters are given a source that answers from the stand-ins of the case, because the locked
environment of these tests holds no transfer library. Where the new code hands something on in
another form than the legacy code, the entry does the step that follows in another system: it
unpacks, which ``normalization`` does, and it states the span of days as a project would, because
the start date of the legacy script is a project's choice.

The tide gage adapters import the transfer when they send, so a stand-in of that module answers
their requests from the stand-in tide service. A cut keeps every cell the rectangle touches; the
legacy code keeps the cells whose centre lies in it, so the comparison takes those.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import re
import subprocess
import sys
import tarfile
import types
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

import geopandas
import numpy as np
import xarray as xr

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.input import cut
from hydro_fetch.acquisition.records import RetrievedFile, clear_unit, held_files, publish_unit
from hydro_fetch.acquisition.source import Asked
from hydro_fetch.acquisition.sources.aorc import Aorc
from hydro_fetch.acquisition.sources.older_mrms import MrmsIowaState, MrmsReanalysis
from hydro_fetch.acquisition.sources.tide_gages import HourlyLevel, SixMinuteLevel, SixMinutePrediction
from hydro_fetch.equivalence.red_on_arrival import entry
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX
from hydro_fetch.product.relation import stored_files
from hydro_fetch.query import region as query_region

_HPC = "_old_code_to_refactor/hpc"
AA = f"{_HPC}/aa_download_mrms_nssl.sh:1-36"
AB = f"{_HPC}/ab_unzip_mrms_grib_nssl.sh:1-52"
C = f"{_HPC}/c_download_mrms_mesonet.sh:1-102"
CMBN = f"{_HPC}/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:182-410"

_CHANGED = "2024-10-02 00:00"
_START = date(2024, 9, 27)


def _asked(*days: date) -> Asked:
    return Asked(days, None, None, None, {}, None, None, datetime.now)


def _stand_in(si, program: str, *arguments: str) -> bytes:
    return subprocess.run([str(si.folder / program), *arguments], check=True, capture_output=True).stdout


class _Headers:
    """The source of the reanalysis: it answers the request for the headers of an archive."""

    def head(self, address):
        return types.SimpleNamespace(headers={"Content-Length": "1", "Last-Modified": "Wed, 02 Oct 2024 00:00:00 GMT"})


class _Pages:
    """The source of Iowa State: the names of ``names_of(address)`` on a page in the server's form."""

    def __init__(self, names_of):
        self.names_of = names_of

    def list(self, address, read_page):
        folder = address.split(".edu/", 1)[1].rstrip("/")
        rows = "".join(
            f'<tr><td><a href="{name}">{name}</a></td><td align="right">{_CHANGED}  </td><td align="right">1K</td></tr>'
            for name in self.names_of(address)
        )
        page = (
            f"<html><head><title>Index of /{folder}</title></head><body><table>"
            f"<tr><th>Name</th><th>Last modified</th><th>Size</th></tr>{rows}</table></body></html>"
        )
        entries, _ = read_page(types.SimpleNamespace(status=200, content=page.encode()))
        return entries


@entry(AA)
def _reanalysis_year(inputs):
    folder, si = inputs["folder"], inputs["si"]
    year = 2000 + inputs["array_task"]
    [item] = MrmsReanalysis(_Headers()).look_up(_asked(date(year, 1, 1))).files
    handed_on = folder / item.name
    _stand_in(si, "wget", item.address, "-O", str(handed_on))
    with tarfile.open(handed_on) as archive:
        names = sorted(member.name for member in archive.getmembers() if member.isfile())
    return {"addresses": np.str_(item.address), "files": np.str_("\n".join(names))}


@entry(AB)
def _unpack_a_day_of_each_year(inputs):
    raw = inputs["folder"] / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_nssl"
    adapter = MrmsReanalysis(_Headers())
    unpacked = []
    for year in range(2001, 2012):
        day = date(year, 1, 1) + timedelta(days=inputs["array_task"] - 1)
        answer = adapter.look_up(_asked(day))
        assert day in answer.holds, day
        # The archive of the year holds the day. Unpacking is done here, as ``normalization`` does it.
        for packed in sorted(raw.glob(f"*_{day:%Y%m%d}-*.gz")):
            packed.with_suffix("").write_bytes(gzip.decompress(packed.read_bytes()))
            packed.unlink()
            unpacked.append(packed.name)
    files = sorted(path.relative_to(raw).as_posix() for path in raw.rglob("*") if path.is_file())
    content = [f"{name}:{hashlib.sha256((raw / name).read_bytes()).hexdigest()}" for name in files]
    return {
        "files": np.str_("\n".join(files)),
        "gunzipped": np.str_("\n".join(unpacked)),
        "content": np.str_("\n".join(content)),
    }


def _record(root: Path, dataset: str, name: str, content: bytes) -> Path:
    """Publish one held file, as an earlier retrieval would have, and return its path."""
    with claimed(root, "case") as claim:
        incoming = clear_unit(claim, dataset, f"{dataset}-case", [name])
        target = incoming / Path(name).name
        target.write_bytes(content)
        item = RetrievedFile(
            name,
            name,
            "2024-10-02T00:00:00Z",
            len(content),
            hashlib.sha256(content).hexdigest(),
            _CHANGED,
            ("2024-10-01",),
            "all",
            target.relative_to(root).as_posix(),
        )
        record = publish_unit(claim, dataset, f"{dataset}-case", [item], job="case", keep=True)
    return root / record.files[0].path


@entry(C)
def _iowa_days(inputs):
    folder, si = inputs["folder"], inputs["si"]
    raw = folder / "repo" / "data" / "raw_data" / "raw_data" / "mrms_grib_mesonet"
    store = folder / "store"
    addresses: list[str] = []

    def names_of(address):
        addresses.append(address)
        page = _stand_in(si, "wget", address, "-O", "-").decode()
        return re.findall(r'href="([^"]+)"', page)

    adapter = MrmsIowaState(_Pages(names_of))
    existing = {path.name for path in raw.glob("*.grib2")}
    hours = set(existing)
    skipped, downloaded = [], []
    for year in (2024, 2025):
        day = date(year, 1, 1) + timedelta(days=inputs["array_task"] - 1)
        if not _START <= day < si.clock.day:
            continue
        files = sorted(adapter.look_up(_asked(day)).files, key=lambda item: item.name)
        for item in files:
            # The case holds the unpacked file; the store holds the packed one under its record.
            if Path(item.name).stem in existing:
                _record(store, adapter.dataset, item.name, b"existing mesonet payload\n")
        held = held_files(store, adapter.dataset, {item.name: item.mark for item in files})
        for item in files:
            name = Path(item.name).name
            if item.name in held:
                skipped.append(name)
                continue
            addresses.append(item.address)
            _stand_in(si, "wget", item.address, "-O", str(folder / name))
            downloaded.append(name)
            hours.add(Path(name).stem)
    stamps = sorted(
        datetime.strptime(name.removesuffix(".grib2").removeprefix("MRMS_PrecipRate_"), "%Y%m%d-%H%M%S").strftime(
            "%Y-%m-%dT%H:%M"
        )
        for name in hours
    )
    return {
        "addresses": np.str_("\n".join(addresses)),
        "data_hours": np.str_("\n".join(stamps)),
        "skipped": np.str_("\n".join(skipped)),
        "downloaded": np.str_("\n".join(downloaded)),
    }


@entry(CMBN, lines=((257, 284),))
def _damaged_file(inputs):
    damaged = inputs["damaged"]
    day = datetime.strptime(inputs["in_date"], "%Y%m%d").date()
    root = damaged.parent / "store"
    name = f"{day:%Y/%m/%d}/mrms/ncep/PrecipRate/{damaged.name}.gz"
    # The store holds the packed file with its record, and its bytes are then damaged.
    _record(root, MrmsIowaState.dataset, name, inputs["packed"]).write_bytes(damaged.read_bytes())
    adapter = MrmsIowaState(_Pages(lambda address: [f"{damaged.name}.gz"]))
    files = adapter.look_up(_asked(day)).files
    held = held_files(root, adapter.dataset, {item.name: item.mark for item in files})
    asked_again = [item.address for item in files if item.name not in held]
    # The file is fetched as the legacy code fetches it, and unpacked as ``normalization`` does.
    fetched, _ = inputs["retrieve"](asked_again[0], str(damaged.parent / f"{damaged.name}.gz"))
    return {
        "address": np.str_("\n".join(asked_again)),
        "content": np.str_(gzip.decompress(Path(fetched).read_bytes()).decode()),
    }


_A2 = "_old_code_to_refactor/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py"
_WL = "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py"
D = f"{_HPC}/d_download_AORC.sh:1-65"
LISTING = f"{_HPC}/_i_extract_mrms_at_gages.py:39-52"
AT_GAGES = f"{_HPC}/_i_extract_mrms_at_gages.py:69-145"
CLIP_OTHER = f"{_HPC}/__utils.py:94-104"
CLIP_DOMAIN = f"{_HPC}/_da2_resampling_to_same_tstep.py:208-214"

_BUCKET = "noaa-nws-aorc-v1-1-1km"


class _Listed(NamedTuple):
    name: str
    address: str
    mark: str | None
    length: int | None


class _TransferFailedError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.lacking = (types.SimpleNamespace(reason=reason, error="TransferError"),)


def _fetch_files(source, files, directory, **_):
    fetched = []
    for item in files:
        content = source.content(item)
        path = Path(directory) / item.name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        fetched.append(
            types.SimpleNamespace(
                path=str(path),
                length=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                retrieved_at="2025-01-02T00:00:00Z",
            )
        )
    return fetched


@contextlib.contextmanager
def _transfer():
    """Stand in for the transfer module: a source answers each file with its content."""
    module = types.ModuleType("hydro_fetch.acquisition.transfer")
    vars(module).update(
        Listed=_Listed,
        Repetition=types.SimpleNamespace,
        TooLarge=type("TooLarge", (Exception,), {}),
        TransferFailed=_TransferFailedError,
        fetch_files=_fetch_files,
    )
    with mock.patch.dict(sys.modules, {module.__name__: module}):
        yield


# ---- AORC ----


class _Bucket:
    """The source of the AORC bucket, answering from the stand-in S3 store."""

    def __init__(self, store):
        self.objects = {
            key.removeprefix(f"{_BUCKET}/"): value for key, value in store.objects.items() if key.startswith(_BUCKET)
        }
        self.asked: list[str] = []

    def list(self, prefix):
        self.asked.append(prefix)
        return [
            _Listed(name, f"s3://{_BUCKET}/{name}", "stand-in", len(content))
            for name, content in sorted(self.objects.items())
            if name.startswith(prefix)
        ]

    def content(self, item):
        return self.objects[item.name]


@entry(D)
def _aorc_year(inputs):
    year = 2023 + inputs["array_task"]
    days = [date(year, 1, 1) + timedelta(days=step) for step in range((date(year + 1, 1, 1) - date(year, 1, 1)).days)]
    source = _Bucket(inputs["si"].s3)
    with _transfer():
        answer = Aorc(source).look_up(_asked(*days))
    assert not answer.failed, answer.failed
    stores = dict.fromkeys(f"s3://{_BUCKET}/{prefix.split('/', 1)[0]}/" for prefix in source.asked)
    parts = sorted(item.name for item in answer.files if re.search(r"/APCP_surface/\d+\.\d+\.\d+$", item.name))
    return {
        "addresses": np.str_("\n".join(stores)),
        "files": np.str_("\n".join(f"data/{name}" for name in parts)),
    }


@entry(f"{_A2}:1-29")
def _aorc_constants(inputs):
    # The end year is a project's choice.
    return {"current_year": 2024, "base_url": np.str_(f"s3://{_BUCKET}")}


def _centres(data, rectangle):
    """The cells of a cut whose centre lies in the rectangle."""
    west, south, east, north = rectangle
    latitude, longitude = data.latitude.values, data.longitude.values
    return data.isel(
        latitude=np.flatnonzero((latitude >= south) & (latitude <= north)),
        longitude=np.flatnonzero((longitude >= west) & (longitude <= east)),
    )


def _bare(data):
    """Without the coordinate system and the attributes the cut states on the coordinates."""
    data = data.drop_vars("spatial_ref")
    for name in data.coords:
        data[name].attrs = {}
    return data


def _grid_of(data):
    """The grid of an input with two or more cells on each axis."""
    edges, counts = [], []
    for values in (data.longitude.values, data.latitude.values):
        half = (values[1] - values[0]) / 2.0
        edges.append((float(values[0] - half), float(values[-1] + half)))
        counts.append(values.size)
    return Grid(crs="EPSG:4326", x=edges[0], y=edges[1], nx=counts[0], ny=counts[1])


def _aorc_rain(inputs, end_year: int):
    """The rain of 1979 up to ``end_year`` at the gages: the years and the name are a project's."""
    gages = geopandas.read_file(inputs["shp"])
    location = query_region.location_from(gages, "points", "equivalence-case")
    parts, rectangle = [], None
    for year in range(1979, end_year):
        store = xr.open_zarr(inputs["folder"] / f"{year}.zarr").rio.write_crs("EPSG:4326")
        if rectangle is None:
            buffer = query_region.Buffer(2.5, "km")
            rectangle = query_region.region_on(location, buffer, _grid_of(store)).rectangle
        parts.append(cut(store, rectangle)["APCP_surface"])
    rain = _bare(xr.concat(parts, "time").rename("rainrate")).load()
    # Longitudes from 0 to 360, as the project writes them.
    if float(rain.longitude.min()) < 0:
        rain = rain.assign_coords(longitude=rain.longitude + 360)
    return {"rainrate": rain.astype("float64")}


@entry(f"{_A2}:50-68")
def _aorc_years(inputs):
    return _aorc_rain(inputs, 1981)


@entry(f"{_A2}:69-71")
def _aorc_to_now(inputs):
    return _aorc_rain(inputs, inputs["end_year"])


# ---- the cut of a grid to a rectangle ----


def _cut_rain(inputs, buffer):
    location = query_region.location_from(inputs["frame"], "polygon", "equivalence-case")
    rectangle = query_region.region_on(location, buffer, inputs["grid"]).rectangle
    data = inputs["dataset"].rio.write_crs("EPSG:4326")
    return {"clipped": _bare(_centres(cut(data, rectangle), rectangle).rainrate)}


@entry(CLIP_OTHER, lines=((101, 103),))
def _cut_to_another_grid(inputs):
    return _cut_rain(inputs, None)


@entry(CLIP_DOMAIN, lines=((212, 213),))
def _cut_to_domain(inputs):
    return _cut_rain(inputs, query_region.Buffer(0.2, "degrees"))


@entry(AT_GAGES, lines=((98, 99),))
def _cut_at_gages(inputs):
    # The box of the case is in the longitudes of -180 to 180 and the files in 0 to 360.
    rectangle = (inputs["minx"] + 360, inputs["miny"], inputs["maxx"] + 360, inputs["maxy"])
    cuts = []
    for path in sorted(inputs["lst_f_mrms"]):
        with xr.open_zarr(path) as data:
            kept = cut(data.rio.write_crs("EPSG:4326"), rectangle)
            cuts.append((kept.latitude.values, kept.longitude.values))
    latitude, longitude = cuts[0]
    assert all(np.array_equal(latitude, y) and np.array_equal(longitude, x) for y, x in cuts)
    return {"cut_latitude": latitude, "cut_longitude": longitude}


@entry(LISTING)
def _stored_products(inputs):
    folder = Path(inputs["fldr_mrms"])
    # The store of the project: a product has its record beside it, and the quality file is none.
    for product in [path for path in folder.iterdir() if "qaqc" not in path.name]:
        year = product.name.partition("_")[0]
        record = {
            "@id": ROOT_ID,
            "retrieved_span": json.dumps({"valid_time": [f"{year}-01-01T00:00:00", f"{year}-12-31T23:55:00"]}),
            "time_stamp_position": json.dumps("interval_start"),
            "timestep": json.dumps("PT2M"),
        }
        product.with_name(product.name + SIDECAR_SUFFIX).write_text(json.dumps({"@graph": [record]}))
    year = inputs["year"]
    days = None if year == "all" else (date(int(year), 1, 1), date(int(year), 12, 31))
    return {"files": np.asarray([path.name for path in stored_files(folder, days=days)], dtype=str)}


# ---- tide gages ----

_STATION = "8638610"
_DATUM = "NAVD"
_RECORD_START = date(1927, 7, 1)
_LOCAL_TIME = "lst"
_GAGES = (SixMinuteLevel, SixMinutePrediction, HourlyLevel)
_LEGACY_PRODUCTS = ("water_level", "predictions", "hourly_height", "high_low")


def _span(first: date, last: date) -> set[date]:
    return {first + timedelta(days=step) for step in range((last - first).days + 1)}


def _bounds_of(query) -> tuple[date, date]:
    first, last = (datetime.strptime(query[key], "%Y%m%d").date() for key in ("begin_date", "end_date"))
    return first, last


class _TideApi:
    """The source of the CO-OPS data API: it holds the rows the stand-in service gave for the old calls."""

    def __init__(self, inputs, spans):
        station = inputs["si"].tide.module().Station(_STATION)
        self.failing = set(inputs["fail"])
        self.rows = {
            gage.product: [
                (stamp.to_pydatetime(), float(value))
                for first, last in spans
                for stamp, value in station.get_data(
                    begin_date=f"{first:%Y%m%d}", end_date=f"{last:%Y%m%d}", product=gage.product
                )["v"].items()
            ]
            for gage in _GAGES
        }
        self.queries: list[dict[str, str]] = []

    def content(self, item):
        query = dict(parse_qsl(urlsplit(item.address).query))
        self.queries.append(query)
        product = query["product"]
        if product in self.failing:
            raise _TransferFailedError(f"stand-in refused {product}")
        first, last = _bounds_of(query)
        rows = [
            {"t": f"{stamp:%Y-%m-%d %H:%M}", "v": repr(value)}
            for stamp, value in self.rows[product]
            if first <= stamp.date() <= last
        ]
        if not rows:
            return json.dumps({"error": {"message": "No data was found."}}).encode()
        return json.dumps({"predictions" if product == "predictions" else "data": rows}).encode()


def _retrieve_tides(inputs, spans):
    """Ask each product for the days of the old calls, in the legacy unit and local time."""
    source = _TideApi(inputs, spans)
    store = inputs["folder"] / "store"
    days = tuple(sorted(set().union(*(_span(*span) for span in spans))))
    answers = {}
    with _transfer():
        for gage in _GAGES:
            adapter = gage(source, sleep=lambda seconds: None)
            adapter.clock = _LOCAL_TIME
            asked = Asked(days, _STATION, _DATUM, None, {}, store / "runs" / "case" / "replies", None, datetime.now)
            answers[gage.product] = adapter.look_up(asked)
    return source, store, answers


def _readings(store: Path, answers, product: str):
    """The values and times of the replies of one product; a product not retrieved has none."""
    rows = []
    for item in answers[product].files if product in answers else ():
        document = json.loads((store / item.reply.path).read_bytes())
        rows += document["predictions" if product == "predictions" else "data"]
    rows.sort(key=lambda row: row["t"])
    return (
        np.array([float(row["v"]) for row in rows], dtype="float64"),
        np.array([row["t"].replace(" ", "T") for row in rows], dtype="datetime64[ns]"),
    )


def _requests(source, spans) -> np.str_:
    """The requests sent, joined to the spans of the old calls: a span is listed when they cover it."""
    sent: dict[str, set[date]] = {}
    forms = set()
    for query in source.queries:
        sent.setdefault(query["product"], set()).update(_span(*_bounds_of(query)))
        forms.add((query["station"], query["datum"], query["units"], query["time_zone"]))
    asked = set().union(*(_span(*span) for span in spans))
    assert all(days <= asked for days in sent.values()), "a request goes beyond the old calls"
    ((station, datum, units, time_zone),) = forms
    return np.str_(
        "\n".join(
            f"{station}|{gage.product}|{first:%Y%m%d}|{last:%Y%m%d}|{datum}|{units}|{time_zone}"
            for first, last in spans
            for gage in _GAGES
            if _span(first, last) <= sent.get(gage.product, set())
        )
    )


def _errors(answers) -> np.str_:
    messages = dict.fromkeys(
        f"{product} failed to download. Error: {reason}"
        for product, answer in answers.items()
        for _, reason in answer.failed
    )
    return np.str_("; ".join(messages))


@entry(f"{_WL}:10-74")
def _tide_settings(inputs):
    # The station, its record start and its position are what a project states.
    today = inputs["today"]
    return {
        "sta_id": np.str_(_STATION),
        "record_start": np.str_(f"{_RECORD_START:%Y%m%d}"),
        "begin_year": _RECORD_START.year,
        "end_year": today.year,
        "end_md": np.str_(f"{today:%m%d}"),
        "years": np.arange(_RECORD_START.year, today.year + 1, dtype=np.int64),
        "prods": np.asarray([gage.product for gage in _GAGES], dtype=str),
        "datum": np.str_(_DATUM),
        "units": np.str_(HourlyLevel.unit),
        "time_zone": np.str_(_LOCAL_TIME),
        "lat": 36.9464,
        "lon": -76.3303,
    }


@entry(f"{_WL}:75-122")
def _tide_products(inputs):
    spans = [(_RECORD_START, inputs["si"].clock.day)]
    source, store, answers = _retrieve_tides(inputs, spans)
    outputs = {"errors": _errors(answers), "requests": _requests(source, spans)}
    if inputs["fail"]:
        counts = [int(bool(product in answers and answers[product].files)) for product in _LEGACY_PRODUCTS]
        outputs["counts"] = np.array(counts, dtype=np.int64)
        return outputs
    for product in _LEGACY_PRODUCTS:
        # No high and low waters are retrieved (DQ-2).
        outputs[f"{product}_values"], outputs[f"{product}_index"] = _readings(store, answers, product)
    return outputs


@entry(f"{_WL}:123-206")
def _tide_years(inputs):
    today = inputs["si"].clock.day
    # The day before the record and the first day of its first year, then each year.
    spans = [(date(_RECORD_START.year - 1, 12, 31), date(_RECORD_START.year, 1, 1))]
    spans += [
        (max(date(year, 1, 1), _RECORD_START), min(date(year, 12, 31), today))
        for year in range(_RECORD_START.year, today.year + 1)
    ]
    source, store, answers = _retrieve_tides(inputs, spans)
    outputs, counts = {}, []
    for product in _LEGACY_PRODUCTS:
        values, index = _readings(store, answers, product)
        held = set(index.astype("datetime64[D]").tolist())
        counts.append(sum(bool(held & _span(*span)) for span in spans))
        # The case compares no values of a product whose calls failed.
        if product not in inputs["fail"]:
            outputs[f"{product}_values"] = values
    outputs["counts"] = np.array(counts, dtype=np.int64)
    # A failed call leaves its days unknown and stops no year.
    outputs["problems"] = np.str_("; ".join("none" for _ in range(_RECORD_START.year, today.year + 1)))
    outputs["requests"] = _requests(source, spans)
    return outputs
