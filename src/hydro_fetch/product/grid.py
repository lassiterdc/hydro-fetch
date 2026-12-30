"""The grid a dataset or an option states in the registry.

The form is the coordinate system as text, the outer edges of the cells on x and on y, and the number
of cells on each axis. A grid with unequal cells has no form here.
"""

from __future__ import annotations

from dataclasses import dataclass

from hydro_fetch.failures import ConfigurationError, Problem

__all__ = ["Grid"]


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
            if not edges[0] < edges[1]:
                problems.append(Problem(name, "the outer edges are out of order", edges))
        for name, count in (("nx", self.nx), ("ny", self.ny)):
            if not count >= 1:
                problems.append(Problem(name, "the count of cells is below one", count))
        if problems:
            raise ConfigurationError(problems)
