"""Markers that tag code and change nothing it does: what may be shared later, and what it replaces."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

__all__ = ["PROMOTABLE_ATTR", "promotable", "promoted_module", "replaces"]

PROMOTABLE_ATTR = "__promotable__"
T = TypeVar("T")


def promotable(module: str) -> Callable[[T], T]:
    """Mark a function or class as belonging to the named shared module.

    The wrapped object is returned unchanged apart from the marker attribute, so the decorator
    changes no behaviour, signature or identity.
    """
    if not isinstance(module, str) or not module.strip():
        raise ValueError("promotable() requires a non-empty module name")
    name = module.strip()

    def decorate(obj: T) -> T:
        setattr(obj, PROMOTABLE_ATTR, name)
        return obj

    return decorate


def promoted_module(obj: Any) -> str | None:
    """Return the shared module recorded on `obj`, or None when it carries no marker."""
    value = getattr(obj, PROMOTABLE_ATTR, None)
    return value if isinstance(value, str) else None


def replaces(legacy: str, *, pair_id: str) -> Callable[[T], T]:
    """Mark the current method as replacing `legacy` under `pair_id`; return the function unchanged.

    `legacy` is ``module:function`` of a preserved method, or the key of a stored extraction such
    as ``path:207-273``. The scan that builds the list of pairs reads this decorator from the
    source with ``ast``, and the divergence ledger holds a row for each departure of the pair.
    """
    if not isinstance(legacy, str) or not legacy:
        raise ValueError("legacy must be a non-empty string")
    if not isinstance(pair_id, str) or not pair_id:
        raise ValueError("pair_id must be a non-empty string")

    def mark(function: T) -> T:
        return function

    return mark
