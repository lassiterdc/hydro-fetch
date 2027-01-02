"""The changes a delivery makes for a consumer, each a registered option.

Each option is a function ``option(data, **settings) -> (data, facts)``. ``apply`` resolves a
decision and its selection through the product option registry, runs the registered
implementation and returns the changed data with a ``MethodStep`` that holds the option's
settings and the facts the option reported.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from fractions import Fraction
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
import pint
import xarray as xr

from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import implementation, resolve

__all__ = [
    "FEATURE",
    "FLAG",
    "TIME",
    "DeliveryError",
    "apply",
    "clock_zone",
    "dry_ends",
    "dry_inside",
    "exact_marks",
    "hold",
    "interpolate",
    "linear",
    "marks",
    "shorten",
    "spans",
]

TIME = "time"
FEATURE = "feature"
# The attribute of a mark that is a variable of the kind ``none`` in the product, such as a share.
FLAG = "hydro_fetch_flag"
# Column names a serialized table already uses; a shortened name must not take one of them.
_RESERVED_COLUMNS = ("time", "feature_id")


class DeliveryError(ValueError):
    """A delivery request or a value in it cannot be satisfied."""


def apply(
    data: xr.Dataset,
    decision: str,
    selection: str | None,
    settings: Mapping[str, Any] | None = None,
) -> tuple[xr.Dataset, MethodStep]:
    """Resolve `decision` to `selection`, run its option and return the data with the step.

    The step holds the option's settings, the facts the option reported and every variable the
    returned data produces. An unknown decision or option is refused by the registry.
    """
    step = resolve(decision, selection, settings)
    changed, facts = implementation(step)(data, **step.settings)
    produces = tuple(map(str, changed.data_vars))
    columns = facts.get("columns") if isinstance(facts, Mapping) else None
    # A step that gives a variable a new name states which input variable each one reads.
    uses = {name: {"input": str(columns.get(name, name))} for name in produces} if isinstance(columns, Mapping) else {}
    return changed, replace(
        step,
        settings={**step.settings, **facts},
        produces=produces,
        uses=uses,
    )


def _iso(timestamp: Any) -> str:
    stamp = pd.Timestamp(timestamp)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("UTC").tz_localize(None)
    return stamp.isoformat() + "Z"


def spans(mask: np.ndarray, times: pd.DatetimeIndex) -> list[list[str]]:
    """Return the first and last time of each unbroken True stretch of `mask`, in UTC."""
    edges = np.flatnonzero(np.diff(np.r_[0, mask.astype("i1"), 0]))
    return [[_iso(times[a]), _iso(times[b - 1])] for a, b in zip(edges[::2], edges[1::2], strict=True)]


def marks(data: xr.Dataset) -> list[str]:
    """Return the names of the data's coordinates that are no dimension."""
    return sorted(str(name) for name in data.coords if str(name) not in data.dims)


def exact_marks(data: xr.Dataset) -> list[str]:
    """Return the marks a shapefile holds as text too: the float marks that are flags, such as shares."""
    return [name for name in marks(data) if data[name].attrs.get(FLAG) and data[name].dtype.kind == "f"]


def _inner(column: np.ndarray) -> slice:
    found = np.flatnonzero(~np.isnan(column))
    return slice(found[0], found[-1] + 1) if found.size else slice(0, 0)


def _filled(
    data: xr.Dataset,
    fill: Callable[[pd.DatetimeIndex, np.ndarray], None],
) -> tuple[xr.Dataset, dict[str, Any]]:
    """Apply `fill` in place to each series and report the times it changed."""
    out = data.copy()
    times: dict[str, dict[str, list[list[str]]]] = {}
    index = data.indexes[TIME]
    features = data[FEATURE].values
    for name in data.data_vars:
        values = np.asarray(data[name].transpose(TIME, FEATURE).values, dtype="float64")
        changed = values.copy()
        for position in range(changed.shape[1]):
            fill(index, changed[:, position])
            hit = np.isnan(values[:, position]) & ~np.isnan(changed[:, position])
            if hit.any():
                times.setdefault(str(name), {})[str(features[position])] = spans(hit, index)
        out[name] = ((TIME, FEATURE), changed, dict(data[name].attrs))
    return out, {"times": times}


def interpolate(data: xr.Dataset) -> tuple[xr.Dataset, dict[str, Any]]:
    """Fill interior gaps by linear interpolation over the time index; ends stay missing."""

    def fill(times: pd.DatetimeIndex, column: np.ndarray) -> None:
        inside = _inner(column)
        if not inside.stop:
            return
        ticks = times.asi8[inside]
        known = ~np.isnan(column[inside])
        column[inside] = np.where(
            known,
            column[inside],
            np.interp(
                (ticks - ticks[0]).astype(float),
                (ticks[known] - ticks[0]).astype(float),
                column[inside][known],
            ),
        )

    return _filled(data, fill)


def dry_inside(data: xr.Dataset) -> tuple[xr.Dataset, dict[str, Any]]:
    """Write a zero at each missing time between the first and the last reading."""

    def fill(_times: pd.DatetimeIndex, column: np.ndarray) -> None:
        inside = _inner(column)
        if inside.stop:
            column[inside] = np.where(np.isnan(column[inside]), 0.0, column[inside])

    return _filled(data, fill)


def dry_ends(data: xr.Dataset) -> tuple[xr.Dataset, dict[str, Any]]:
    """Write a zero at each missing time before the first reading or after the last."""

    def fill(_times: pd.DatetimeIndex, column: np.ndarray) -> None:
        missing = np.isnan(column)
        missing[_inner(column)] = False
        column[missing] = 0.0

    return _filled(data, fill)


def hold(data: xr.Dataset) -> tuple[xr.Dataset, dict[str, Any]]:
    """Hold the first reading to the start of the run and the last to its end."""

    def fill(_times: pd.DatetimeIndex, column: np.ndarray) -> None:
        inside = _inner(column)
        if inside.stop:
            column[: inside.start] = column[inside.start]
            column[inside.stop :] = column[inside.stop - 1]

    return _filled(data, fill)


@cache
def _unit_registry() -> pint.UnitRegistry:
    return pint.UnitRegistry(non_int_type=Fraction)


def _offset_unit(registry: pint.UnitRegistry, text: str) -> bool:
    """Return whether the unit names an offset unit such as degrees Celsius."""
    definitions = getattr(registry, "_units", {})
    for name in registry.Unit(text)._units:
        converter = getattr(definitions.get(name), "converter", None)
        if getattr(converter, "offset", 0) != 0:
            return True
    return False


def _terminates(denominator: int) -> bool:
    """Return whether the fraction ends as a decimal number."""
    for prime in (2, 5):
        while denominator % prime == 0:
            denominator //= prime
    return denominator == 1


def _scale(source: str, target: str) -> tuple[str, float]:
    """Return how to convert `source` to `target`: multiply by, or divide by, this number."""
    registry = _unit_registry()
    try:
        factor = registry.Quantity(Fraction(1), source).to(target)
        zero = registry.Quantity(Fraction(0), source).to(target)
    except Exception as exc:
        raise DeliveryError(f"units {source!r} to {target!r}: {exc}") from exc
    if zero.magnitude != 0 or _offset_unit(registry, source) or _offset_unit(registry, target):
        raise DeliveryError(f"units {source!r} to {target!r}: an offset unit cannot be converted")
    value = Fraction(factor.magnitude) if not isinstance(factor.magnitude, Fraction) else factor.magnitude
    inverse = 1 / value
    if not _terminates(value.denominator) and _terminates(inverse.denominator):
        return "divide_by", float(inverse)
    return "multiply_by", float(value)


def linear(data: xr.Dataset, target: str) -> tuple[xr.Dataset, dict[str, Any]]:
    """Convert each variable from its recorded unit to `target` by an exact factor."""
    out = data.copy()
    factors: dict[str, dict[str, Any]] = {}
    for name in data.data_vars:
        units = data[name].attrs.get("units")
        if not isinstance(units, str) or not units:
            raise DeliveryError(f"{name}: no unit to convert")
        how, number = _scale(units, target)
        values = data[name].astype("float64")
        converted = values * number if how == "multiply_by" else values / number
        out[name] = converted.assign_attrs(units=target)
        factors[str(name)] = {"from": units, how: number}
    return out, {"factors": factors}


def _offset_text(delta: Any) -> str:
    seconds = int(round(pd.Timedelta(delta).total_seconds()))
    sign = "-" if seconds < 0 else "+"
    seconds = abs(seconds)
    return f"{sign}{seconds // 3600:02d}:{seconds % 3600 // 60:02d}"


_OFFSET_CLOCK = re.compile(r"^[+-]\d{2}:\d{2}$")


def _checked_clock(clock: str) -> str:
    """Return `clock` when it is a UTC offset or a zone name, or refuse it."""
    if isinstance(clock, str) and _OFFSET_CLOCK.fullmatch(clock):
        return clock
    if isinstance(clock, str) and clock:
        try:
            ZoneInfo(clock)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise DeliveryError(f"clock {clock!r} is not a zone name or an offset") from exc
        return clock
    raise DeliveryError(f"clock {clock!r} is not a zone name or an offset")


def clock_zone(data: xr.Dataset, clock: str) -> tuple[xr.Dataset, dict[str, Any]]:
    """Record the offsets that occur when the UTC stamps are read on `clock`."""
    _checked_clock(clock)
    index = data.indexes[TIME]
    try:
        utc = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
        local = utc.tz_convert(clock)
    except (LookupError, ValueError, TypeError) as exc:
        raise DeliveryError(f"clock {clock!r}: {exc}") from exc
    offsets = sorted({_offset_text(stamp.utcoffset()) for stamp in local})
    return data, {"utc_offsets": offsets}


def _cut(text: str, limit: int) -> str:
    """Return the longest prefix of `text` that holds at most `limit` UTF-8 bytes."""
    pieces: list[str] = []
    used = 0
    for character in text:
        size = len(character.encode("utf-8"))
        if used + size > limit:
            break
        pieces.append(character)
        used += size
    return "".join(pieces)


def _free_name(full: str, room: int, taken: set[str], endings: tuple[str, ...]) -> str:
    """Return a name of at most `room` bytes whose columns are free of `taken`."""

    def free(candidate: str) -> bool:
        return all((candidate + ending).casefold() not in taken for ending in endings)

    candidate = _cut(full, room)
    if not candidate:
        raise DeliveryError(f"{full!r} does not fit in {room} bytes")
    if free(candidate):
        return candidate
    number = 1
    while True:
        digits = str(number)
        limit = room - len(digits)
        if limit < 0:
            raise DeliveryError(f"{full!r} cannot be shortened to {room} bytes without a collision")
        candidate = _cut(full, limit) + digits
        if free(candidate):
            return candidate
        number += 1


def shorten(data: xr.Dataset, length: int = 10, suffix: str = "_t") -> tuple[xr.Dataset, dict[str, Any]]:
    """Shorten the variable and coordinate names to `length` UTF-8 bytes and record the map.

    A variable, and a mark of `exact_marks`, reserves room for its exact-text column, whose name
    is the shortened name plus `suffix`. Names are cut at a whole character and kept apart without regard to case, with the
    text columns and the fixed columns `time` and `feature_id` counted as taken.
    """
    if not isinstance(length, int) or isinstance(length, bool) or length < 1:
        raise DeliveryError(f"name length {length!r} is not a positive integer")
    if not isinstance(suffix, str) or not suffix:
        raise DeliveryError(f"suffix {suffix!r} is not a non-empty string")
    suffix_bytes = len(suffix.encode("utf-8"))
    taken = {name.casefold() for name in (*_RESERVED_COLUMNS, *(str(dim) for dim in data.dims))}
    assigned: dict[str, str] = {}
    variables = [str(name) for name in data.data_vars]
    exact = {*variables, *exact_marks(data)}
    for full in [*variables, *marks(data)]:
        has_text = full in exact
        endings = ("", suffix) if has_text else ("",)
        room = length - (suffix_bytes if has_text else 0)
        if room < 1:
            raise DeliveryError(f"name length {length} is too small for suffix {suffix!r}")
        short = _free_name(full, room, taken, endings)
        taken |= {(short + ending).casefold() for ending in endings}
        assigned[full] = short
    renamed = data.rename({full: short for full, short in assigned.items() if full != short})
    return renamed, {"columns": {short: full for full, short in assigned.items()}}
