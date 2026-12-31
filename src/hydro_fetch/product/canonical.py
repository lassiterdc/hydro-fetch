"""The one canonical JSON serializer: sorted keys, compact separators, finite numbers only."""

from __future__ import annotations

import json
from typing import Any

from hydro_fetch.markers import promotable

__all__ = ["CanonicalJSONError", "canonical_bytes", "canonical_json"]


class CanonicalJSONError(ValueError):
    """Raised when a value cannot be written as canonical JSON."""


@promotable("shared.canonical_json")
def canonical_json(value: Any) -> str:
    """Return canonical JSON text for `value`.

    Object keys are sorted, separators are compact and non-ASCII text is kept as UTF-8, so equal
    data in any key order yields one string. A NaN or an infinity is refused.
    """
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise CanonicalJSONError(str(exc)) from exc


@promotable("shared.canonical_json")
def canonical_bytes(value: Any) -> bytes:
    """Return the canonical JSON text for `value` encoded as UTF-8."""
    return canonical_json(value).encode("utf-8")
