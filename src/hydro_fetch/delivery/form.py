"""The contract a delivery form states about itself, and the step that records the form used.

Each format whose writer is named in the profile may hold ``FORMS`` in the module of that writer:
a mapping from the format name to a ``Form``. ``load_form`` reads the form there and refuses a
format whose module holds no ``FORMS``.

``registered`` is the option of the decision ``delivery_form``. Its value version stands for the
code that writes every form, so a change to that code is stated like a change to any other option.

The data a writer gets may hold the attribute ``SAME_MAP``: for a product that states its map, the
first feature with the same map entries for each feature.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

import xarray as xr

from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.product.profile import load_profile

__all__ = ["SAME_MAP", "Form", "load_form", "registered"]

SAME_MAP = "hydro_fetch_same_map"


@dataclass(frozen=True)
class Form:
    """The facts a delivery form states in its own module.

    ``fills_gaps``: the form's reader supplies values of its own, so the request carries
    ``run_period`` and the treatment keys.
    ``fixed_offset``: the format has no UTC offset on each row, so a clock whose offset changes
    between the first and the last time of the delivery or the run is refused.
    ``name_length``: the byte limit of a name in this format, or None when names are kept whole.
    ``settings``: the request keys the form itself requires, beyond the shared keys.
    ``holds_intervals``: the form's reader applies a value from its stamp for one time step, so
    stamps at the end of an interval are moved to its start and the last row covers its interval.
    ``refuses``: the treatments of missing readings that do not suit the form, each with the reason.
    ``check``: called by ``deliver`` as ``check(data, fields, settings)`` after the product is
    read and before any change; it raises ``DeliveryError`` when the request does not suit the
    form. ``fields`` holds the product's record fields, either canonical JSON text or decoded.
    ``uses``: for a format whose reader treats several quantities differently, the facts of each
    use by its name. The request then names one under ``use``, and the other facts here are not read.
    """

    fills_gaps: bool = False
    fixed_offset: bool = False
    name_length: int | None = None
    settings: tuple[str, ...] = ()
    holds_intervals: bool = False
    refuses: Mapping[str, str] = field(default_factory=dict)
    check: Callable[..., None] | None = None
    uses: Mapping[str, Form] = field(default_factory=dict)


def load_form(name: Any) -> Form:
    """Return the form's own facts, found in the module of the profile's writer entry."""
    if not isinstance(name, str) or not name:
        raise DeliveryError(f"form {name!r}: not a named form")
    entry = load_profile().formats.get(name)
    if entry is None:
        raise DeliveryError(f"form {name!r}: not a format of the profile")
    module_name = entry.writer.split(":", 1)[0]
    forms = getattr(import_module(module_name), "FORMS", None)
    if not isinstance(forms, Mapping) or name not in forms:
        raise DeliveryError(f"form {name!r}: the module {module_name} of its writer holds no FORMS entry")
    return forms[name]


def registered(data: xr.Dataset) -> tuple[xr.Dataset, dict[str, Any]]:
    """Change nothing: the step stands for the form, and ``deliver`` states the request in it."""
    return data, {}
