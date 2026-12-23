"""Physical declarations of a product and their check against the product class.

The profile names the physical fields and gives each class a status for each. A fact is stated
either once for the whole product, as a value or as a ``{variable: value}`` mapping, or on the
data variables as an attribute of the field's name. Every variable also states how it marks
missing data, so that a missing value never reads back as zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np
import xarray as xr

from hydro_fetch.product.canonical import CanonicalJSONError, canonical_json
from hydro_fetch.product.container import FIELD_PREFIX
from hydro_fetch.product.profile import Profile, load_profile

__all__ = ["NOT_APPLICABLE", "SchemaError", "declare"]

NOT_APPLICABLE = "not applicable"
MARKER_KEYS = ("_FillValue", "missing_value")


class SchemaError(ValueError):
    """A physical fact is missing, contradictory or not allowed for the product class."""


def _stated(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip()) and value != NOT_APPLICABLE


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
) -> dict[str, str]:
    """Check the physical facts of `data` for the class `class_name` and serialize them.

    Returns canonical JSON text per physical field, ready to be written as the record fields.
    A field the class does not apply to reads ``"not applicable"``. An unstated optional field is
    left out. `SchemaError` names the field or variable at fault.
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

    out: dict[str, str] = {}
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
                    raise SchemaError(f"{field_name}: required for class {class_name} and not stated")
                continue
        try:
            out[field_name] = canonical_json(value)
        except CanonicalJSONError as exc:
            raise SchemaError(f"{field_name}: {exc}") from exc
    return out
