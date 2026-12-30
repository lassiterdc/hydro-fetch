"""The contract a delivery form states about itself.

Each format whose writer is named in the profile may hold ``FORMS`` in the module of that writer:
a mapping from the format name to a ``Form``. ``deliver`` reads the form there and refuses a
format whose module holds no ``FORMS``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

__all__ = ["Form"]


@dataclass(frozen=True)
class Form:
    """The facts a delivery form states in its own module.

    ``fills_gaps``: the form's reader supplies values of its own, so the request carries
    ``run_period`` and the treatment keys.
    ``fixed_offset``: the format has no UTC offset on each row, so a clock whose offset changes
    between the first and the last time of the delivery or the run is refused.
    ``name_length``: the byte limit of a name in this format, or None when names are kept whole.
    ``settings``: the request keys the form itself requires, beyond the shared keys.
    ``check``: called by ``deliver`` as ``check(data, fields, settings)`` after the product is
    read and before any change; it raises ``DeliveryError`` when the request does not suit the
    form. ``fields`` holds the product's record fields, either canonical JSON text or decoded.
    """

    fills_gaps: bool = False
    fixed_offset: bool = False
    name_length: int | None = None
    settings: tuple[str, ...] = ()
    check: Callable[..., None] | None = None
