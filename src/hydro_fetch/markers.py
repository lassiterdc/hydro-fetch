"""Shared-utility markers: tag code that could later be promoted without extracting it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

__all__ = ["PROMOTABLE_ATTR", "promotable", "promoted_module"]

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
