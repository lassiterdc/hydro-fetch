"""Made-up values as the steps pass them on, and made-up products written by `product`."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr
import yaml

from hydro_fetch.product import options
from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.options import resolve
from hydro_fetch.product.record import Retrieval
from hydro_fetch.resampling.share import Sampled

RUN = RunContext("code", "config")
UNITS = {"rate": "mm/h", "amount": "mm", "level": "m"}
SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]]}
AREA = {"crs": "EPSG:4326", "geometry": SQUARE}
# One dataset for each kind of quantity: its variable, kind and instant or period.
DATASETS = {
    "radar": ("rain", "rate", "period"),
    "gauge": ("stage", "level", "instant"),
    "sensor": ("spot", "rate", "instant"),
}


def day(number: int) -> date:
    return date(2026, 1, number)


def stamps(start: str, stop: str, minutes: int) -> np.ndarray:
    """Return the stamps from `start` up to `stop`, every `minutes`."""
    return np.arange(np.datetime64(start, "m"), np.datetime64(stop, "m"), minutes).astype("datetime64[ns]")


def sampled(
    values: Any,
    times: np.ndarray,
    timestep: str,
    *,
    kind: str = "rate",
    position: str = "interval_start",
    unit: str | None = None,
    time_share: Any = None,
    area_share: Any = None,
    steps: tuple[MethodStep, ...] = (),
) -> Sampled:
    def array(data: Any) -> xr.DataArray | None:
        if data is None:
            return None
        data = np.asarray(data, dtype="float64")
        return xr.DataArray(data, coords={"time": times}, dims=("time", *("y", "x")[: data.ndim - 1]))

    return Sampled(
        array(values),
        array(time_share),
        array(area_share),
        kind,
        unit or UNITS[kind],
        timestep,
        position,
        steps=steps,
    )


def reduce(option: str, timestep: str, smallest_share: float = 0.0) -> MethodStep:
    return resolve("temporal_reducer", option, {"timestep": timestep, "smallest_share": smallest_share})


def reading_of(option: str) -> MethodStep:
    return resolve("instant_rate_period", option)


def register(folder: Path, monkeypatch: Any) -> None:
    """Use a copy of the shipped registry with the made-up datasets, which it does not list."""
    document = yaml.safe_load(options.REGISTRY_PATH.read_text(encoding="utf-8"))
    for name, (variable, kind, time) in DATASETS.items():
        quantity = {"kind": kind, "time": time}
        if time == "period":
            quantity["closing_file"] = "same_day"
        document["datasets"][name] = {
            "text": f"Made-up {variable} for the tests.",
            "state": "supported",
            "quantities": {variable: quantity},
            "classes": ["grid"],
            "axes": ["valid_time", "horizontal"],
            "arose": "observed",
            "version": "1",
            "first_day": "2026-01-01",
            "grid": {"crs": "EPSG:4326", "x": [0, 2], "y": [0, 2], "nx": 2, "ny": 2},
        }
    path = folder / "options.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def product(
    target: Path,
    dataset: str,
    times: np.ndarray,
    values: Any,
    timestep: str,
    *,
    position: str = "interval_start",
) -> Path:
    """Write a product of `dataset` on a grid of `values.shape[1:]` cells, as retrieval would."""
    variable, kind, _ = DATASETS[dataset]
    values = np.asarray(values, dtype="float32")
    data = xr.Dataset({variable: (("time", "y", "x"), values)}, coords={"time": times})
    extent = {
        "valid_time": [f"{np.datetime_as_string(t, unit='s')}Z" for t in (times[0], times[-1])],
        "horizontal": AREA,
    }
    physical = {
        "units": UNITS[kind],
        "quantity_kind": kind,
        "timestep": timestep,
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": position,
    }
    first, last = (str(t.astype("datetime64[D]")) for t in (times[0], times[-1]))
    retrieval = Retrieval(
        "https://example.org/unit", "2026-02-02T00:00:00Z", 10, "0" * 64, dataset, "unit", (first, last), "c", "m"
    )
    origin = FromRequest(SourceEntry(dataset, "1", "observed"), [retrieval], (), {})
    artifact = Artifact(data, target, "grid", "netcdf", extent, extent, [variable], physical=physical)
    return emit(artifact, origin=origin, run_context=RUN)


def requested(days: Sequence[date]) -> dict[str, Any]:
    return {"valid_time": [f"{days[0]}T00:00:00Z", f"{days[1]}T23:00:00Z"], "horizontal": AREA}
