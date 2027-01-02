"""Physical declarations of a product and their check against the product class.

The profile names the physical fields and gives each class a status for each. A fact is stated
either once for the whole product, as a value or as a ``{variable: value}`` mapping, or on the
data variables as an attribute of the field's name. Every variable also states how it marks
missing data, so that a missing value never reads back as zero.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any
from uuid import uuid4

import numpy as np
import xarray as xr

from hydro_fetch.product.canonical import CanonicalJSONError, canonical_json
from hydro_fetch.product.container import BLOCK_BYTES, FIELD_PREFIX
from hydro_fetch.product.profile import Profile, load_profile

__all__ = ["NOT_APPLICABLE", "SchemaError", "ValueWatch", "declare"]

NOT_APPLICABLE = "not applicable"
MARKER_KEYS = ("_FillValue", "missing_value")
CALENDAR_STEPS = ("P1M", "P1Y")
FORECAST_REFERENCE = "forecast_reference_time"


class SchemaError(ValueError):
    """A physical fact is missing, contradictory or not allowed for the product class."""


def _stated(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip()) and value != NOT_APPLICABLE


def _block_check(variable: xr.DataArray) -> Callable[[np.ndarray], bool]:
    """Return the test of whether a block of `variable` holds a value that is not missing."""
    markers: list[Any] = []
    for source, packed in ((variable.attrs, False), (variable.encoding, True)):
        for key in MARKER_KEYS:
            if source.get(key) is None:
                continue
            array = np.asarray(source[key]).ravel()
            if array.dtype.kind not in "iufc":
                continue
            if packed:  # decoded values: the marker is stored packed
                array = array * source.get("scale_factor", 1) + source.get("add_offset", 0)
            markers.extend(array)

    def block_valid(values: np.ndarray) -> bool:
        if values.size == 0:
            return False
        kind = values.dtype.kind
        if kind in "bUSOT":
            return True
        if kind in "iufc":
            valid = np.ones(values.shape, dtype=bool)
            if kind in "fc":
                valid &= ~np.isnan(values)
            for marker in markers:
                valid &= values != (values.dtype.type(marker) if kind == "f" else marker)
            return bool(valid.any())
        if kind in "mM":
            return bool((~np.isnat(values)).any())
        return True

    return block_valid


class ValueWatch:
    """Notes, as the blocks of a lazy variable are worked out, whether one holds a value.

    `seen` stays false when no block was noted, as when the blocks ran in another process; then
    `holds` reads the variable.
    """

    def __init__(self, variable: xr.DataArray) -> None:
        self.variable = variable
        self.valid = _block_check(variable)
        self.seen = self.found = False

    def _note(self, block: np.ndarray) -> np.ndarray:
        if block.size:
            # Blocks run side by side: one without a value must not undo one with a value.
            if not self.found and self.valid(block):
                self.found = True
            self.seen = True
        return block

    def watched(self, variable: xr.Variable) -> xr.Variable:
        """Return `variable` with each block of its values passing through this watch."""
        data = variable.data
        return variable.copy(
            data=data.map_blocks(self._note, dtype=data.dtype, meta=data._meta, name=f"watch-{uuid4().hex}")
        )

    def holds(self) -> bool:
        """Whether the variable holds a value; only after it has been worked out once."""
        return self.found if self.seen else _has_valid_value(self.variable)


def _has_valid_value(variable: xr.DataArray) -> bool:
    """Whether `variable` holds a value that is not missing, reading one block at a time."""
    block_valid = _block_check(variable)
    if variable.ndim == 0:
        return block_valid(np.asarray(variable.values))
    first = variable.dims[0]
    row = variable.dtype.itemsize or 1
    for size in variable.shape[1:]:
        row *= size
    step = max(1, BLOCK_BYTES // max(1, row))
    for start in range(0, variable.shape[0], step):
        if block_valid(np.asarray(variable.isel({first: slice(start, start + step)}).values)):
            return True
    return False


def _per_variable(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else value


def _check_allowed(field_name: str, value: Any, allowed: tuple[str, ...], names: list[str]) -> None:
    if not allowed or value == NOT_APPLICABLE:
        return
    if isinstance(value, Mapping):
        for name in sorted(value):
            if value[name] not in allowed:
                raise SchemaError(f"{field_name}: {name}: {value[name]!r} is not one of {', '.join(allowed)}")
    elif value not in allowed:
        raise SchemaError(f"{field_name}: {', '.join(names)}: {value!r} is not one of {', '.join(allowed)}")


def _marked_forecast(name: str, coord: xr.DataArray) -> bool:
    return name == FORECAST_REFERENCE or str(coord.attrs.get("standard_name", "")) == FORECAST_REFERENCE


def _time_coordinate(name: str, variable: xr.DataArray, data: xr.Dataset) -> str | None:
    """Return the dimension coordinate of `variable` that holds dates and is not a forecast time."""
    candidates = []
    for dim in map(str, variable.dims):
        if dim not in data.coords:
            continue
        coord = data.coords[dim]
        if tuple(map(str, coord.dims)) != (dim,) or coord.dtype.kind != "M" or _marked_forecast(dim, coord):
            continue
        candidates.append(dim)
    if not candidates:
        return None
    for dim in candidates:
        if str(data.coords[dim].attrs.get("standard_name", "")) == "time":
            return dim
    return candidates[0]


def _calendar_kind(timestep: Any, name: str) -> str | None:
    if not isinstance(timestep, str):
        return None
    text = timestep.strip()
    date_part = text[1:].split("T", 1)[0] if text.startswith("P") else ""
    if "Y" not in date_part and "M" not in date_part:
        return None
    if text in CALENDAR_STEPS:
        return text
    raise SchemaError(f"{name}: timestep {timestep!r}: only P1M and P1Y are accepted as lengths in months or years")


def _check_calendar(data: xr.Dataset, names: list[str], resolved: Mapping[str, Any]) -> None:
    """Refuse calendar time steps whose product facts or stamps do not fit them."""
    for name in names:
        timestep = _per_variable(resolved.get("timestep"), name)
        kind = _calendar_kind(timestep, name)
        if kind is None:
            continue
        zone = _per_variable(resolved.get("timezone"), name)
        if zone != "UTC":
            raise SchemaError(f"timezone {zone!r}: time step {timestep} requires UTC")
        position = _per_variable(resolved.get("time_stamp_position"), name)
        if position == "interval_end":
            raise SchemaError(f"time_stamp_position {position!r}: refused with time step {timestep}")
        coord_name = _time_coordinate(name, data[name], data)
        if coord_name is None:
            raise SchemaError(f"{name}: time step {timestep} needs a time coordinate holding dates")
        values = np.asarray(data.coords[coord_name].values)
        unit = "M" if kind == "P1M" else "Y"
        starts = values.astype(f"datetime64[{unit}]").astype(values.dtype)
        bad = np.flatnonzero(values != starts)
        if bad.size:
            when = "00:00 on the first of a month" if unit == "M" else "00:00 on 1 January"
            raise SchemaError(
                f"{name}: time step {timestep}: the stamp {values[bad[0]]!s} of {coord_name} is not {when}"
            )


def _check_marker(name: str, variable: xr.DataArray) -> None:
    """Refuse a variable whose missing values would be lost or would read as zero."""
    facts = {**variable.encoding, **variable.attrs}
    stored = np.dtype(facts.get("dtype", variable.dtype))
    markers = [facts[key] for key in MARKER_KEYS if facts.get(key) is not None]
    if not markers:
        if stored.kind in "iu" and variable.dtype.kind != "b":
            raise SchemaError(f"{name}: stored as {stored} and states no marker for missing data")
        return
    scale, offset = facts.get("scale_factor", 1), facts.get("add_offset", 0)
    if any(
        np.any(np.asarray(marker) * scale + offset == 0) for marker in markers if np.asarray(marker).dtype.kind in "iuf"
    ):
        raise SchemaError(f"{name}: marks missing data with a value that reads as zero")


def _resolve(field_name: str, data: xr.Dataset, names: list[str], given: Any) -> Any:
    """Return the stated value of one fact: one value, a mapping per variable, or None."""
    on_variables = {name: data[name].attrs[field_name] for name in names if _stated(data[name].attrs.get(field_name))}
    if isinstance(given, Mapping):
        if set(given) != set(names) or not all(_stated(value) for value in given.values()):
            raise SchemaError(f"{field_name}: must be stated for each of {', '.join(names)}")
        clashes = sorted(name for name, value in on_variables.items() if given[name] != value)
        if clashes:
            raise SchemaError(f"{field_name}: the attribute of {', '.join(clashes)} contradicts the declaration")
        return dict(given)
    if on_variables:
        if _stated(given):
            clashes = sorted(name for name, value in on_variables.items() if value != given)
            if clashes:
                raise SchemaError(f"{field_name}: the attribute of {', '.join(clashes)} contradicts the declaration")
            return given
        missing = [name for name in names if name not in on_variables]
        if missing:
            raise SchemaError(f"{field_name}: missing for {', '.join(missing)}")
        return on_variables
    return given if _stated(given) else None


def declare(
    data: xr.Dataset,
    class_name: str,
    physical: Mapping[str, Any] | None = None,
    *,
    profile: Profile | None = None,
    calendar: bool = True,
    watched: Collection[str] = (),
) -> dict[str, str]:
    """Check the physical facts of `data` for the class `class_name` and serialize them.

    Returns canonical JSON text per physical field, ready to be written as the record fields.
    A field the class does not apply to reads ``"not applicable"``. An unstated optional field is
    left out. `SchemaError` names the field or variable at fault. `calendar` applies the rules on
    calendar time steps and is false for a delivery format, whose time zone is its reader's clock.
    The variables in `watched` are not read here: the caller asks a `ValueWatch` for their values.
    """
    profile = profile or load_profile()
    if class_name not in profile.classes:
        raise SchemaError(f"class {class_name!r} is not declared in the profile")
    physical = dict(physical or {})
    fields = profile.fields_in("physical")
    unknown = sorted(set(physical) - set(fields))
    if unknown:
        raise SchemaError(f"unknown physical field(s) {', '.join(unknown)}")
    names = [str(name) for name in data.data_vars if not str(name).startswith(FIELD_PREFIX)]
    if not names:
        raise SchemaError("a product holds at least one data variable")
    for name in names:
        _check_marker(name, data[name])
        if name not in watched and not _has_valid_value(data[name]):
            raise SchemaError(f"{name}: holds no valid value")

    resolved: dict[str, Any] = {}
    for field_name in fields:
        status = profile.status(class_name, field_name)
        given = physical.get(field_name)
        if status == "not_applicable":
            # A variable attribute of this name is the caller's own metadata, not a declaration.
            if given is not None and given != NOT_APPLICABLE:
                raise SchemaError(f"{field_name}: does not apply to class {class_name}")
            value: Any = NOT_APPLICABLE
        else:
            value = _resolve(field_name, data, names, given)
            if value is None:
                if status == "required":
                    raise SchemaError(
                        f"{field_name}: required for class {class_name} and not stated for {', '.join(names)}"
                    )
                continue
        _check_allowed(field_name, value, profile.fields[field_name].values, names)
        resolved[field_name] = value
    if calendar:
        _check_calendar(data, names, resolved)
    out: dict[str, str] = {}
    for field_name, value in resolved.items():
        try:
            out[field_name] = canonical_json(value)
        except CanonicalJSONError as exc:
            raise SchemaError(f"{field_name}: {exc}") from exc
    return out
