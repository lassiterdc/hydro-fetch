"""Canonical products for the delivery tests to read, and the registry that lets them be emitted."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xarray as xr
import yaml

from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import Retrieval

__all__ = ["DATASET", "OPTIONS", "PACKAGE", "REPO", "RUN", "grid", "source", "write_registry"]

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "src" / "hydro_fetch"
OPTIONS = PACKAGE / "product" / "options.yaml"

DATASET = "gauge"
RUN = RunContext("code-identity", "config-identity", {"host": "test-node"})
RETRIEVAL = Retrieval(
    "https://example.org/unit.nc",
    "2024-01-01T00:00:00Z",
    10,
    "0" * 64,
    DATASET,
    "unit.nc",
    ("2024-01-01", "2024-01-01"),
    "coverage of the gauge",
    "mark-1",
)


def _iso(stamp: Any) -> str:
    return pd.Timestamp(stamp).isoformat() + "Z"


def write_registry(directory: str | Path, units: Mapping[str, str] | None = None) -> Path:
    """Write the package's option registry with one supported source dataset, and return its path.

    `units` replaces the unit a product holds for a kind of quantity.
    """
    document = yaml.safe_load(OPTIONS.read_text(encoding="utf-8"))
    document["units"].update(units or {})
    document["datasets"][DATASET] = {
        "text": "an entry of a test",
        "state": "supported",
        "quantities": {
            "water_level": {"kind": "level", "time": "instant"},
            "rain": {"kind": "amount", "time": "period", "closing_file": "same_day"},
            "rain_rate": {"kind": "rate", "time": "period", "closing_file": "same_day"},
            "rain_moment": {"kind": "rate", "time": "instant"},
        },
        "classes": ["time_series"],
        "axes": ["valid_time"],
        "arose": "observed",
        "version": "1",
        "first_day": "2024-01-01",
        "grid": "none",
        "full_domain": {
            "crs": "EPSG:4326",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[-85.0, 30.0], [-84.0, 30.0], [-84.0, 31.0], [-85.0, 31.0], [-85.0, 30.0]]],
            },
        },
    }
    path = Path(directory) / "options.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def source(
    path: str | Path,
    rows: Mapping[str, Any] | None = None,
    *,
    features: tuple[str, ...] | None = ("A",),
    times: Any = None,
    units: str | Mapping[str, str] = "m",
    datum: str | Mapping[str, str] | None = "NAVD88",
    timestep: str = "PT1H",
    time_stamp_position: str | Mapping[str, str] = "instantaneous",
    quantity: str = "water_level",
    quantity_kind: str | Mapping[str, str] = "level",
    timezone: str = "UTC",
    crs: str = "EPSG:4326",
    feature_id: Any = None,
    feature_authority: str = "NOAA CO-OPS",
    marks: Mapping[str, Any] | None = None,
    format: str = "netcdf",
    extent: Mapping[str, Any] | None = None,
    requested: Mapping[str, Any] | None = None,
    lost_days: Mapping[str, Any] | None = None,
    product_class: str = "time_series",
) -> Path:
    """Emit a product of series for a delivery test to read, and return its path.

    A variable whose kind in `quantity_kind` is ``none``, such as a share, holds no quantity of the
    dataset. A coordinate of `marks` on ``map_entry`` is a part of the map of a reduced product.
    """
    stamps = pd.DatetimeIndex(pd.date_range("2024-01-01 00:00", periods=3, freq="h") if times is None else times)
    defaults = {"water": [[1.0], [2.0], [3.0]] if features is not None else [1.0, 2.0, 3.0]}
    variables: dict[str, Any] = {}
    for name, values in (rows or defaults).items():
        dims = ("time",) if features is None else ("time", "feature")
        shape = (len(stamps),) if features is None else (len(stamps), len(features))
        variables[name] = (dims, np.asarray(values, dtype="float64").reshape(shape))
    coords: dict[str, Any] = {"time": stamps}
    if features is not None:
        coords["feature"] = list(features)
    coords.update(marks or {})
    data = xr.Dataset(variables, coords=coords)

    ids = feature_id if feature_id is not None else ("A" if features is None else list(features))
    physical: dict[str, Any] = {
        "units": units,
        "quantity_kind": quantity_kind,
        "timestep": timestep,
        "timezone": timezone,
        "crs": crs,
        "time_stamp_position": time_stamp_position,
    }
    if datum is not None:
        physical["datum"] = datum
    extension = {"feature_id": ids, "feature_authority": feature_authority}
    span = dict(extent) if extent is not None else {"valid_time": [_iso(stamps[0]), _iso(stamps[-1])]}
    asked = dict(requested) if requested is not None else span
    artifact = Artifact(
        data,
        Path(path),
        product_class,
        format,
        span,
        asked,
        list(variables),
        physical=physical,
        extension=extension,
    )
    origin = FromRequest(
        SourceEntry(DATASET, "1", "observed"),
        [RETRIEVAL],
        lost_days=lost_days or {},
        quantities={
            name: quantity
            for name in variables
            if (quantity_kind if isinstance(quantity_kind, str) else quantity_kind[name]) != "none"
        },
    )
    return emit(artifact, origin=origin, run_context=RUN)


def grid(path: str | Path, *, format: str = "netcdf", lost_days: Mapping[str, Any] | None = None) -> Path:
    """Emit a grid product, which carries no feature identifiers, and return its path."""
    stamps = pd.date_range("2024-01-01 00:00", periods=3, freq="h")
    data = xr.Dataset(
        {"rain": (("time", "y", "x"), np.ones((len(stamps), 2, 2), dtype="float64"))},
        coords={"time": stamps, "y": [0.0, 1.0], "x": [0.0, 1.0]},
    )
    span = {"valid_time": [_iso(stamps[0]), _iso(stamps[-1])]}
    physical = {
        "units": "mm",
        "quantity_kind": "amount",
        "timestep": "PT1H",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": "interval_start",
    }
    artifact = Artifact(data, Path(path), "grid", format, span, span, ["rain"], physical=physical, extension={})
    origin = FromRequest(SourceEntry(DATASET, "1", "observed"), [RETRIEVAL], lost_days=lost_days or {})
    return emit(artifact, origin=origin, run_context=RUN)
