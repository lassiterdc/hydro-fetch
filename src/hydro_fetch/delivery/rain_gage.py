"""What rainfall adds to the SWMM time series form.

A SWMM rain gage applies a row from its stamp for one recording interval. So the stamps of a
product that mark the end of an interval are moved to its start, the last row covers one interval
after its stamp, and the settings SWMM cannot read from the file are stated in the header.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.delivery.changes import FEATURE, TIME, DeliveryError
from hydro_fetch.markers import replaces

__all__ = ["check", "interval_start", "settings_of_gage"]

# For each kind of quantity, the rainfall type of the gage and the unit system of each unit.
RAINFALL_TYPES = {"rate": "INTENSITY", "amount": "VOLUME"}
UNIT_SYSTEMS = {
    "rate": {"in/h": "US", "mm/h": "SI"},
    "amount": {"in": "US", "mm": "SI"},
}
FLOW_UNITS = {"US": "CFS, GPM or MGD", "SI": "CMS, LPS or MLD"}
POSITIONS = ("interval_start", "interval_end")
# SWMM looks up the rate one second ahead of its clock, so a rate can begin one second early. At one
# minute that is a sixtieth of the interval; at one second the first rate is never applied.
SHORTEST_INTERVAL = 60


def _decoded(value: Any) -> Any:
    """Return a record field's value: decode canonical JSON text, or pass a value through."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _facts(value: Any, names: list[str]) -> dict[str, Any]:
    """Return a fact of the record for each variable."""
    decoded = _decoded(value)
    return {name: decoded.get(name) if isinstance(decoded, Mapping) else decoded for name in names}


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:308-335",
    pair_id="swmm-rain-stamps",
)
def interval_start(data: xr.Dataset, timestep: str) -> tuple[xr.Dataset, dict[str, Any]]:
    """Move each stamp from the end of its interval to the start, one `timestep` earlier."""
    moved = data.indexes[TIME] - pd.Timedelta(timestep)
    return data.assign_coords({TIME: moved}), {"from": "interval_end", "to": "interval_start"}


def _recording_interval(timestep: Any) -> str:
    """Return the time step as SWMM reads a recording interval, hours:minutes[:seconds]."""
    try:
        seconds = pd.Timedelta(timestep).total_seconds()
    except (TypeError, ValueError) as exc:
        raise DeliveryError(f"timestep {timestep!r}: not a fixed-length duration") from exc
    if not seconds >= SHORTEST_INTERVAL or seconds != int(seconds):
        raise DeliveryError(f"timestep {timestep!r}: a rain gage needs whole seconds and at least one minute")
    hours, rest = divmod(int(seconds), 3600)
    text = f"{hours}:{rest // 60:02d}"
    return f"{text}:{rest % 60:02d}" if rest % 60 else text


def settings_of_gage(kind: str, units: str, timestep: Any) -> dict[str, str]:
    """Return the settings of the rain gage that the user of the model enters by hand."""
    system = UNIT_SYSTEMS[kind].get(units)
    if system is None:
        raise DeliveryError(f"units {units!r}: a rainfall {kind} for SWMM is in {' or '.join(UNIT_SYSTEMS[kind])}")
    return {
        "data source": "TIMESERIES",
        "rainfall type": RAINFALL_TYPES[kind],
        "recording interval": _recording_interval(timestep),
        "unit system": f"{system}, flow units {FLOW_UNITS[system]}",
    }


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:308-335",
    pair_id="swmm-negative-rain",
)
def check(data: xr.Dataset, fields: Mapping[str, Any], settings: Mapping[str, Any]) -> None:
    """Refuse a product or a request that a SWMM rain gage would apply wrongly."""
    names = [str(name) for name in data.data_vars]
    kinds = _facts(fields.get("quantity_kind"), names)
    positions = _facts(fields.get("time_stamp_position"), names)
    timesteps = _facts(fields.get("timestep"), names)
    for name in names:
        if kinds[name] not in RAINFALL_TYPES:
            raise DeliveryError(f"{name}: its kind is {kinds[name]!r}; rainfall is a rate or an amount")
        if positions[name] not in POSITIONS:
            raise DeliveryError(
                f"{name}: its time_stamp_position is {positions[name]!r}; a rain gage needs a stamp at the "
                "start or the end of an interval"
            )
        settings_of_gage(kinds[name], str(settings.get("units")), timesteps[name])
        values = np.asarray(data[name].transpose(TIME, FEATURE).values, dtype="float64")
        negative = np.argwhere(values < 0)
        if len(negative):
            row, column = negative[0]
            raise DeliveryError(
                f"{name} at feature {str(data[FEATURE].values[column])!r}: {float(values[row, column])!r} at "
                f"{pd.Timestamp(data.indexes[TIME][row]).isoformat()}Z: rainfall cannot be negative"
            )
    if len(set(positions.values())) > 1:
        raise DeliveryError(f"time_stamp_position: the variables share one time axis and state {positions!r}")
