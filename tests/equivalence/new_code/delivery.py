"""Table of new code for the delivery system.

Each entry builds the canonical product the legacy lines had as a table, delivers it with
``deliver`` and brings the delivered files to the shape of the legacy ones. The rows compared are
the bytes of the delivered rows. Taken away are only the rows a legacy file never held: dry steps,
and times whose reading was missing. The divergence ledger states each of these departures.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import geopandas
import numpy as np
import pandas as pd

from hydro_fetch.equivalence.red_on_arrival import entry
from tests.delivery import products

SCRIPTS = "_old_code_to_refactor/from_multidriver_swg"
RAIN_TABLE = f"{SCRIPTS}/_b_gen_wshed-precip-tseries-from-mrms.py:308-335"
RAIN_FILES = f"{SCRIPTS}/_b_gen_wshed-precip-tseries-from-mrms.py:336-346"
LEVEL_EXPORTS = f"{SCRIPTS}/_a_dwnld_and_process_water-level-data.py:207-273"

RAIN_HEADER = [";;MRMS Precipitation Data", ";;Rainfall (in/hr)"]
LEVEL_HEADER = [";;Sewells Point Water Level Data", ";;Water Level (ft)"]
# Columns of the legacy rainfall table that are no gage.
NO_GAGE = ("rain_mean", "bias_corrected")
SWMM = "swmm_time_series"
# Lines that convert no unit are compared on a product held in the unit of the old table.
OLD_UNITS = {"rate": "in/h", "level": "ft"}


@contextmanager
def _workplace(units: dict[str, str] | None = None) -> Iterator[Path]:
    """Give a folder, with an option registry that lists the source of the products made there.

    `units` replaces the unit a product holds for a kind of quantity.
    """
    from hydro_fetch.product import options

    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        with mock.patch.object(options, "REGISTRY_PATH", products.write_registry(folder, units)):
            yield folder


def _deliver(product: Path, form: str, name: str, **settings: object) -> Path:
    from hydro_fetch.delivery.deliver import deliver

    request = {"clock": "UTC", **settings}
    return deliver(product, form, product.parent / name, request, run_context=products.RUN)


def _rows(file: Path) -> list[str]:
    return [line for line in file.read_text(encoding="utf-8").splitlines() if not line.startswith(";")]


def _wet_rows(frame: pd.DataFrame, units: str, marks: dict[str, object] | None = None) -> dict[str, list[str]]:
    """Deliver the rain rates of `frame`, one column for each gage, and return each file's wet rows."""
    step = pd.Timedelta(frame.index[1] - frame.index[0])
    period = [str(frame.index[0]), str(frame.index[-1] + step)]
    with _workplace({"rate": units}) as folder:
        product = products.source(
            folder / "rain.nc",
            {"rain": frame.to_numpy(dtype="float64")},
            features=tuple(str(name) for name in frame.columns),
            times=frame.index.rename("time"),
            units=units,
            datum=None,
            timestep=step.isoformat(),
            time_stamp_position="interval_start",
            quantity="rain_rate",
            quantity_kind="rate",
            marks=marks,
        )
        treatments = {"missing_inside": "dry", "missing_ends": "dry"}
        out = _deliver(product, SWMM, "out", units="in/h", use="rainfall", run_period=period, **treatments)
        files = sorted(out.iterdir())
        found = {file.name.removeprefix("rain@"): _rows(file) for file in files}
    for name, rows in found.items():
        assert len(rows) == len(frame), f"{name}: a time step has no row"
    return {name: [row for row in rows if float(row.split("\t")[2]) != 0.0] for name, rows in found.items()}


@entry(RAIN_TABLE)
def _rain_table(inputs):
    frame = inputs["df_mrms_tseries"]
    # A negative number is a code of the source for no data, which no canonical product holds.
    wet = _wet_rows(frame.where(frame >= 0), "mm/h")
    rows = [(name.removesuffix(".dat"), *row.split("\t")) for name, found in wet.items() for row in found]
    return {
        "station_id": np.array([row[0] for row in rows], dtype=str),
        "date": np.array([row[1] for row in rows], dtype=str),
        "time": np.array([row[2] for row in rows], dtype=str),
        "precip_in": np.array([float(row[3]) for row in rows], dtype="float64"),
    }


@entry(RAIN_FILES)
def _rain_files(inputs):
    table = inputs["df_long"]
    stamps = pd.to_datetime(table["date"] + " " + table["time"], format="%m/%d/%Y %H:%M:%S")
    wide = table.assign(stamp=stamps).pivot(index="stamp", columns="station_id", values="precip_in")
    wide = wide.reindex(columns=list(inputs["gage_ids"])).fillna(0.0)
    gages = [name for name in wide.columns if name not in NO_GAGE]
    # In a canonical product the mean and the flag lie on time alone and are no measured variable.
    marks = {name: ("time", wide[name].to_numpy()) for name in wide.columns if name in NO_GAGE}
    wet = _wet_rows(wide[gages], OLD_UNITS["rate"], marks)
    outputs: dict[str, object] = {"written_rainfall_files": np.array(sorted(f"rain_{name}" for name in wet), dtype=str)}
    for name, rows in wet.items():
        text = "\n".join([*RAIN_HEADER, *rows]) + "\n"
        outputs[f"content_{name.removesuffix('.dat')}"] = np.str_(text)
    return outputs


def _readings(frames: list[pd.DataFrame]) -> pd.Series:
    """Return the first reading at each time, on the UTC clock, with a missing one kept as missing."""
    column = pd.concat(frames)["v"]
    column = column[~column.index.duplicated(keep="first")]
    return column.set_axis(column.index.tz_localize("EST").tz_convert("UTC").tz_localize(None))


def _level_product(path: Path, rows: dict[str, pd.Series], station: dict[str, object], timestep: str) -> Path:
    index = next(iter(rows.values())).index
    return products.source(
        path,
        {name: series.reindex(index).to_numpy() for name, series in rows.items()},
        features=(str(station["name"]),),
        times=index,
        units=OLD_UNITS["level"],
        timestep=timestep,
        marks={"longitude": ("feature", [station["lng"]]), "latitude": ("feature", [station["lat"]])},
    )


def _csv_columns(product: Path, name: str) -> pd.DataFrame:
    """Deliver `product` as CSV and return the rows that hold every reading."""
    table = pd.read_csv(_deliver(product, "csv", name, units="ft")).dropna()
    table["time"] = pd.to_datetime(table["time"], utc=True).dt.tz_localize(None).astype("datetime64[s]")
    return table


def _untreated(file: Path) -> list[str]:
    """Return the rows of a SWMM file without those a treatment of missing readings wrote."""
    from hydro_fetch.delivery import header

    facts = header.parse(file.read_text(encoding="utf-8"))
    written = [
        pd.to_datetime(pair, utc=True).tz_localize(None)
        for step in facts["step_list"]
        for features in step["settings"].get("times", {}).values()
        for pairs in features.values()
        for pair in pairs
    ]
    kept = []
    for row in _rows(file):
        stamp = pd.to_datetime(" ".join(row.split("\t")[:2]), format="%m/%d/%Y %H:%M:%S")
        if not any(first <= stamp <= last for first, last in written):
            kept.append(row)
    return kept


@entry(LEVEL_EXPORTS, lines=((246, 272),))
def _level_exports(inputs):
    station = inputs["sta"].metadata
    level, tide = _readings(inputs["lst_dfs_wl"]), _readings(inputs["lst_dfs_tide_pred"])
    hourly = _readings(inputs["lst_dfs_hourly_height"])
    hourly = hourly[hourly.index.isin(tide.dropna().index)]
    with _workplace({"level": OLD_UNITS["level"]}) as folder:
        product = _level_product(folder / "level.nc", {"water": level, "tide": tide}, station, "PT6M")
        table = _csv_columns(product, "level.csv")
        hours = _csv_columns(_level_product(folder / "hourly.nc", {"water": hourly}, station, "PT1H"), "hourly.csv")
        swmm = _deliver(
            product,
            SWMM,
            "swmm",
            units="ft",
            use="water_level",
            vertical_datum="NAVD88",
            run_period=[str(level.index[0]), str(level.index[-1])],
            missing_inside="interpolate",
        )
        files = [file for file in swmm.iterdir() if file.name.startswith("water@")]
        rows = _untreated(files[0])
        point = geopandas.read_file(_deliver(product, "shapefile", "shape", units="ft") / "series.shp").geometry[0]
        first = json.loads(_deliver(product, "json", "level.json", units="ft").read_text(encoding="utf-8"))[0]
    return {
        "csv_time": table["time"].to_numpy(),
        "csv_waterlevel": table["water"].to_numpy(),
        "csv_tide": table["tide"].to_numpy(),
        "csv_hourly_time": hours["time"].to_numpy(),
        "csv_hourly_waterlevel": hours["water"].to_numpy(),
        "gage_point_coordinates": np.array([point.x, point.y], dtype="f8"),
        "metadata_name": np.array([first["feature_id"]], dtype=str),
        "metadata_lat": np.array(first["latitude"], dtype="f8"),
        "metadata_lng": np.array(first["longitude"], dtype="f8"),
        "swmm_lines": np.array([*LEVEL_HEADER, *rows], dtype=str),
    }
