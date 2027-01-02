"""Table of new code for the normalization system: the product steps against the old texts.

Each entry runs `prepare` or another function of the new code on the inputs of a case and puts the
result in the form of the old outputs. The ledger lists the departures. The made-up grids of the
cases stand for the registered grid, which a `Grid` states. Where the new code refuses what the old
code accepted, the entry asserts the refusal and then does what a person would do about it.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from glob import glob
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.acquisition.input import InputFile
from hydro_fetch.acquisition.records import RetrievedFile
from hydro_fetch.equivalence.red_on_arrival import entry
from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.grid import centres, match, signed
from hydro_fetch.normalization.normalize import _stated_fields, prepare
from hydro_fetch.normalization.readers import SourceFileError, tide_gage
from hydro_fetch.normalization.readers.grib2 import name_time
from hydro_fetch.normalization.sources import Axis, Description, NameTime, Pattern, describe
from hydro_fetch.normalization.times import expected
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import load_registry

_A2 = "_old_code_to_refactor/local/a2_create_mrms_vs_gage_csv.py"
_WSHED = "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py"
_UTILS = "_old_code_to_refactor/hpc/__utils.py"
_CMBN = "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"
_DWLD = "_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py"

_MRMS = describe("mrms_v12")
# The station and datum of the old request, which asked for feet.
_STATION, _DATUM, _FOOT = "8638610", "NAVD", 0.3048
# The old request asked for local standard time, which is five hours behind UTC.
_EST_TO_UTC = pd.Timedelta(hours=5)
# The netCDF files of the old script are no source of the new code, so no description states their names.
_NETCDF_NAMES = NameTime(r"(\d{12})", "%Y%m%d%H%M")

# The registered grid of the made-up day of RainyDay files: two cells by two, centres 35 and 36, -80 and -79.
_DAY_GRID = Grid("EPSG:4326", (-80.5, -78.5), (34.5, 36.5), 2, 2)
_DAY_PATTERN = Pattern(Axis(-80.0, 1.0), Axis(35.0, 1.0), "rows run from south to north")
# The registered grid of the made-up gage files: tenths of a degree from 29.9 to 30.2, longitudes 260 and 261.
_GAGE_GRID = Grid("EPSG:4326", (-100.5, -98.5), (29.85, 30.25), 2, 4)
_GAGE_PATTERN = Pattern(Axis(260.0, 1.0), Axis(29.9, 0.1), "longitudes count from 0 to 360")

# The old code worked the step and the day out of the times. Each case is told apart by the minutes
# between its first two times.
_OLD_STEP_AND_DAY = {
    2: ("PT2M", date(2020, 1, 1)),
    4: ("PT2M", date(2020, 1, 1)),
    5: ("PT5M", date(2019, 12, 31)),
    7: ("PT7M", date(2020, 1, 1)),
    15: ("PT5M", date(2020, 1, 1)),
}


def _records(rain: np.ndarray, times: np.ndarray, latitude: np.ndarray, longitude: np.ndarray) -> xr.Dataset:
    """Return records in the form a reader gives."""
    return xr.Dataset(
        {"number": (("time", "latitude", "longitude"), rain)},
        coords={
            "time": times.astype("datetime64[ns]"),
            "latitude": latitude,
            "longitude": longitude,
            "source_file": ("time", ["made up"] * times.size),
        },
    )


def _prepared(data: xr.Dataset, stamps: np.ndarray | None = None, description: Description = _MRMS) -> xr.DataArray:
    """Return the values `prepare` makes of `data`, on its own times unless `stamps` are given."""
    stamps = np.unique(data["time"].values) if stamps is None else stamps
    product = prepare(data, description, description.quantity, stamps=stamps, lost=(), geometry=None)
    return product[description.quantity]


def _values(product: xr.DataArray) -> np.ndarray:
    """Return the values as a reader of the stored product gets them, as 64-bit numbers."""
    decoded = xr.decode_cf(product.to_dataset(name="values"))["values"]
    return decoded.values.astype(np.float32).astype(np.float64)


def _stated_zone() -> np.str_:
    stated = {"class": "grid", "unit": "mm/h", "kind": {"kind": "rate"}, "timestep": _MRMS.timestep}
    return np.str_(_stated_fields(stated, _MRMS, "EPSG:4326")["timezone"])


def _stamps_of(table: pd.DataFrame) -> np.ndarray:
    times = table["time"].to_numpy()
    data = _records(np.zeros((times.size, 1, 1)), times, np.array([0.0]), np.array([0.0]))
    return _prepared(data)["time"].values.astype("datetime64[s]")


@entry(f"{_A2}:35-40")
def _assign_zone(inputs):
    return {"time": _stamps_of(inputs["df"]), "timezone": _stated_zone()}


@entry(f"{_A2}:41-43")
def _zone_of_both(inputs):
    return {
        "mrms_time": _stamps_of(inputs["mrms"]),
        "ref_time": _stamps_of(inputs["ref"]),
        "mrms_timezone": _stated_zone(),
        "ref_timezone": _stated_zone(),
    }


@entry("_old_code_to_refactor/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py:11-35")
def _joined_files(inputs):
    parts = []
    for path in inputs["files"]:
        with xr.open_dataset(path) as held:
            parts.append(_records(held["rain"].values, held["time"].values, held["lat"].values, held["lon"].values))
            kept = held.attrs["keep"]
    product = _prepared(xr.concat(parts, dim="time", data_vars="all", coords="minimal", compat="override"))
    return {
        "mrms": xr.Dataset(
            {"rain": (("time", "lat", "lon"), _values(product))},
            coords={
                "time": product["time"].values,
                "lat": product["latitude"].values,
                "lon": product["longitude"].values,
            },
            attrs={"keep": kept},
        )
    }


@entry(f"{_UTILS}:135-152")
def _without_helpers(inputs):
    held = inputs["ds"]
    time = np.array(["2020-01-01"], dtype="datetime64[ns]")
    product = _prepared(_records(held["rain"].values[None], time, held["latitude"].values, held["longitude"].values))
    return {
        "ds": xr.Dataset(
            {"rain": (("latitude", "longitude"), _values(product)[0])},
            coords={"latitude": product["latitude"].values, "longitude": product["longitude"].values},
            attrs={"keep": held.attrs["keep"]},
        )
    }


@entry(f"{_WSHED}:139-143")
def _signed_longitudes(inputs):
    held = inputs["ds"]
    return {"longitude": signed(held["longitude"].values), "rain": held["rain"].values}


@entry(f"{_WSHED}:144-149")
def _signed_longitudes_of_three(inputs):
    return {f"{name}_longitude": signed(inputs[f"ds_{name}"]["longitude"].values) for name in ("mrms", "qaqc", "aorc")}


def _registered_corners() -> tuple[np.ndarray, np.ndarray]:
    """Return the cell centres of the registered grid, longitudes in the form of the files."""
    x, y = centres(load_registry().datasets[_MRMS.dataset].grid)
    assert _MRMS.grid is not None
    if _MRMS.grid.x.first > 180:
        x = x % 360
    return x, y


@entry(f"{_UTILS}:153-156")
def _file_longitude(inputs):
    return {"degrees_east": float(_registered_corners()[0][0])}


@entry(f"{_UTILS}:157-196")
def _corners(inputs):
    x, y = _registered_corners()
    return {
        "northwest_latitude": float(y[0]),
        "northwest_longitude": float(x[0]),
        "southeast_latitude": float(y[-1]),
        "southeast_longitude": float(x[-1]),
    }


def _refuses(data: xr.Dataset, description: Description, grid: Grid, file: str) -> None:
    try:
        match(data, description, grid, file)
    except SourceFileError:
        return
    raise AssertionError(f"{file}: the new code takes a grid that is not the registered one")


@entry(f"{_CMBN}:134-168")
def _files_of_a_day(inputs):
    names = inputs["names"]
    paths = glob(names["fldr_mesonet_grib"]) + glob(names["fldr_nssl_grib"])
    if names["use_quantized_data"]:
        paths += glob(names["fldr_mesonet_nc_frm_png"])
    # The old list ran in the order of the names; the new code reads in the order of the times.
    files = sorted(Path(path).name for path in paths)
    description = replace(_MRMS, grid=_DAY_PATTERN)
    for file, held in inputs["datasets"].items():
        if not np.array_equal(held["latitude"].values, [35.0, 36.0]):
            _refuses(held, description, _DAY_GRID, file)
    x, y = centres(_DAY_GRID)
    return {
        "datasets": np.array([file.partition("_")[0] for file in files]),
        "days": np.array([name_time(file, _MRMS.name_time) for file in files], dtype="datetime64[s]"),
        "reference_latitude": y[::-1].astype("f4"),
        "reference_longitude": x.astype("f4"),
    }


@entry(f"{_CMBN}:169-181")
def _time_of_a_name(inputs):
    stated = _NETCDF_NAMES if inputs["fname"].endswith(".nc") else _MRMS.name_time
    return {"timestep": np.datetime64(name_time(inputs["fname"], stated), "s")}


def _placed(files: Sequence[str], datasets) -> xr.Dataset:
    """Return the records of the files on the grid of the day."""
    description = replace(_MRMS, grid=_DAY_PATTERN)
    parts = []
    for file in files:
        held = datasets[file]
        data = _records(held["unknown"].values, held["time"].values, held["latitude"].values, held["longitude"].values)
        if not np.array_equal(data["latitude"].values, [35.0, 36.0]):
            _refuses(data, description, _DAY_GRID, file)
            # A person who knows that the file holds these cells states them.
            data = data.assign_coords(latitude=[35.0, 36.0], longitude=[-80.0, -79.0])
        parts.append(match(data, description, _DAY_GRID, file))
    return xr.concat(parts, dim="time", data_vars="all", coords="minimal", compat="override", join="exact")


@entry(f"{_CMBN}:182-410")
def _combined_day(inputs):
    product = _prepared(_placed([Path(path).name for path in inputs["files"]], inputs["datasets"]))
    # The product runs from north to south.
    product = product.isel(latitude=slice(None, None, -1))
    return {
        "rainrate": _values(product),
        "latitude": product["latitude"].values.astype("f4"),
        "longitude": product["longitude"].values.astype("f4"),
        "time": product["time"].values.astype("datetime64[s]"),
    }


@entry(f"{_CMBN}:429-651")
def _day_rules(inputs):
    held = inputs["ds_comb"]
    times = held["time"].values.astype("datetime64[ns]")
    timestep, day = _OLD_STEP_AND_DAY[int((times[1] - times[0]) / np.timedelta64(1, "m"))]
    position = "interval_end" if held.attrs["time_units"] == "preceding" else "interval_start"
    description = replace(_MRMS, timestep=timestep, time_stamp_position=position)
    # Preparation follows grid placement. Start from the declared reference grid;
    # unlike RainyDay, preparation does not relabel cells from another file.
    data = _records(
        held["rainrate"].values, times, inputs["v_lats_most_recent"].values, inputs["v_lons_most_recent"].values
    )
    product = _prepared(data, expected((day, day), timestep, position), description)
    rain, stamps = _values(product), product["time"].values
    step = pd.Timedelta(timestep)
    if held.attrs["rainrate_units"] == "mm":
        rain = rain / (step / pd.Timedelta("1h"))
    if position == "interval_end":
        # The old stamps stood at the start of each period.
        stamps = stamps - step.to_timedelta64()
    return {
        "rainrate": rain,
        "time": stamps.astype("datetime64[s]"),
        "latitude": product["latitude"].values,
        "longitude": product["longitude"].values,
    }


@entry("_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py:69-145")
def _gage_coordinates(inputs):
    description = replace(_MRMS, grid=_GAGE_PATTERN)
    rows = _GAGE_PATTERN.y.first + _GAGE_PATTERN.y.step * np.arange(_GAGE_GRID.ny)
    shared = []
    for path in inputs["lst_f_mrms"]:
        with xr.open_zarr(path, consolidated=True) as held:
            coords = held[["latitude", "longitude"]].load()
        file = Path(path).name
        # No file holds every row of the grid, so each is refused as it is.
        _refuses(coords, description, _GAGE_GRID, file)
        latitude = coords["latitude"].values
        if np.unique(latitude).size != latitude.size:
            continue
        # A person places the rows of a file on the grid; a file with repeated rows has no place.
        places = [int(np.argmin(np.abs(rows - value))) for value in latitude]
        full = rows.copy()
        full[places] = latitude
        placed = match(
            xr.Dataset(coords={"latitude": full, "longitude": coords["longitude"].values}),
            description,
            _GAGE_GRID,
            file,
        )
        held_rows = placed["latitude"].values[::-1][places]
        shared.append((held_rows, placed["longitude"].values % 360))
    latitude, longitude = shared[0]
    assert all(np.array_equal(latitude, other) and np.array_equal(longitude, side) for other, side in shared[1:])
    return {"rain_latitude": latitude, "rain_longitude": longitude}


def _reply(folder: Path, product: str, frame: pd.DataFrame, metadata) -> InputFile:
    """Write the rows of an old frame as the reply to the request in UTC."""
    rows = [
        {"t": f"{stamp + _EST_TO_UTC:%Y-%m-%d %H:%M}", "v": "" if np.isnan(value) else str(value)}
        for stamp, value in frame["v"].items()
    ]
    if product == "predictions":
        document = {"predictions": rows}
    else:
        station = {"id": _STATION, "lat": str(metadata["lat"]), "lon": str(metadata["lng"])}
        document = {"metadata": station, "data": rows}
    name = f"{_STATION}/{product}/20200101-20200101/{_DATUM}/english/gmt.json"
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    data = path.read_bytes()
    # The reader takes the request from the name; the other facts are made up.
    facts = RetrievedFile(
        name=name,
        address=f"https://example.invalid/{name}",
        retrieved_at="2027-01-01T00:00:00Z",
        length=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        mark=None,
        days=("2020-01-01",),
        area=f"station {_STATION}",
        path=name,
    )
    return InputFile(facts, path)


def _feet(folder: Path, dataset: str, frame: pd.DataFrame, metadata) -> pd.Series:
    """Return the values of the product of an old frame, in feet, at the times that have one."""
    description = describe(dataset)

    def records(rows: pd.DataFrame) -> xr.Dataset:
        item = _reply(folder, description.field["product"], rows, metadata)
        stations = [{"id": _STATION}]
        return tide_gage.read([item], description, description.quantity, None, stations=stations, datum=_DATUM)

    repeated = frame.index.duplicated(keep="first")
    if repeated.any():
        try:
            records(frame)
        except ProcessingError:
            pass
        else:
            raise AssertionError(f"{dataset}: the new code takes two readings of one time that differ")
        # A person keeps the first reading of each time.
    data = records(frame[~repeated])
    times = data["time"].values
    days = times.astype("datetime64[D]")
    stamps = expected((days[0].item(), days[-1].item()), description.timestep, description.time_stamp_position)
    if np.isin(times, stamps).all():
        product = _prepared(data, stamps, description)
    else:
        try:
            _prepared(data, stamps, description)
        except ProcessingError:
            pass
        else:
            raise AssertionError(f"{dataset}: the new code takes a time that is not a stamp of the time step")
        # The made-up reading keeps its time as given, so that its value is compared with the old one.
        product = _prepared(data, description=description)
    series = pd.Series(_values(product)[:, 0] / _FOOT, index=pd.DatetimeIndex(product["time"].values))
    return series.dropna().round(3)


@entry(f"{_DWLD}:207-273")
def _tide_gage_series(inputs):
    metadata = inputs["sta"].metadata
    with tempfile.TemporaryDirectory() as folder:
        level, tide, hourly = (
            _feet(Path(folder), dataset, inputs[frames][0], metadata)
            for dataset, frames in (
                ("tide_gage_level_6min", "lst_dfs_wl"),
                ("tide_gage_prediction_6min", "lst_dfs_tide_pred"),
                ("tide_gage_level_1hr", "lst_dfs_hourly_height"),
            )
        )
    outputs = {}
    for prefix, series in (("surge", level), ("hourly", hourly)):
        both = series.index.intersection(tide.index)
        outputs[f"{prefix}_time"] = both.values.astype("datetime64[s]")
        outputs[f"{prefix}_waterlevel"] = series[both].to_numpy()
        outputs[f"{prefix}_tide"] = tide[both].to_numpy()
    return outputs
