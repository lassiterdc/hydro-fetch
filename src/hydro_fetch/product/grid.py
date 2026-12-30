"""The grid a dataset or an option states in the registry.

The form is the coordinate system as text, the outer edges of the cells on x and on y, and the number
of cells on each axis. The edges are the low and high outer edges, in ascending order, and each
number of cells is an integer of one or more. A grid with unequal cells has no form here.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Integral, Real
from typing import Any

from hydro_fetch.failures import ConfigurationError, Problem

__all__ = ["Grid"]


def _is_edge(value: Any) -> bool:
    if not isinstance(value, Real) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        return False


def _is_edge_pair(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, str | bytes)
        and len(value) == 2
        and all(_is_edge(edge) for edge in value)
    )


@dataclass(frozen=True)
class Grid:
    """A regular grid: coordinate system, outer edges on x and on y, and the count of cells on each."""

    crs: str
    x: tuple[float, float]
    y: tuple[float, float]
    nx: int
    ny: int

    def __post_init__(self) -> None:
        problems: list[Problem] = []
        if not isinstance(self.crs, str) or not self.crs.strip():
            problems.append(Problem("crs", "the coordinate system is empty", self.crs))
        for name, edges in (("x", self.x), ("y", self.y)):
            if not _is_edge_pair(edges):
                problems.append(Problem(name, "the outer edges must be two finite numbers", edges))
            elif not edges[0] < edges[1]:
                problems.append(Problem(name, "the outer edges are out of order", edges))
            else:
                object.__setattr__(self, name, (float(edges[0]), float(edges[1])))
        for name, count in (("nx", self.nx), ("ny", self.ny)):
            if isinstance(count, bool) or not isinstance(count, Integral) or count < 1:
                problems.append(Problem(name, "the count of cells must be an integer of one or more", count))
            else:
                object.__setattr__(self, name, int(count))
        if problems:
            raise ConfigurationError(problems)

    def area(self) -> dict[str, Any]:
        """Return the rectangle of the outer edges as an extent area."""
        x0, x1 = self.x
        y0, y1 = self.y
        return {
            "crs": self.crs,
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]],
            },
        }
