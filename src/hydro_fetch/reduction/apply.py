"""The map from the cells of a grid to named features, and how it is applied to values.

For each feature the entries of the map are added one after another in the order of the map, in
64-bit numbers, so that neither the other features, nor the cells held beside them, nor the length
of a block of times changes a bit of a value. How the map was made is not known here.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from hydro_fetch.product.identity import MethodStep
from hydro_fetch.resampling.share import TOLERANCE, divisible

__all__ = ["AGREE", "CARRY", "SHARE", "Map", "ReductionError", "apply_map", "mark_outputs"]

# What a map does with marks: one cell carries them, an area mean turns them into shares of ground,
# and the preserved mean of equally counted cells carries them once they agree in all its cells.
CARRY = "carry"
SHARE = "share"
AGREE = "agree"
# The message of the old script, which stopped on it.
_MISALIGNED = "there is a misalignment in bias correction status"

# The ground of a feature and of its pieces are measured with corners at different places, so the
# parts of a feature that lies wholly on the grid differ from the whole by about this share at most.
_MEASURE_TOLERANCE = 1e-6


class ReductionError(ValueError):
    """A product cannot be reduced to the features."""


@dataclass(frozen=True, eq=False)
class Map:
    """Which cells each feature uses and how much each one counts.

    For each feature: its name, its point in degrees, its ground in square metres (None for a
    point) and the whole that its parts are divided by. For each entry: the index of the feature,
    the column and row of the cell on the registered grid, the centre of the cell in the system of
    the grid, the part of the feature and whether the cell lies wholly in it. Entries are ordered
    by feature, row and column. `marks` says what happens to marks.
    """

    names: tuple[str, ...]
    points: tuple[tuple[float, float], ...]
    areas: tuple[float | None, ...]
    whole: tuple[float, ...]
    feature: np.ndarray
    column: np.ndarray
    row: np.ndarray
    x: np.ndarray
    y: np.ndarray
    part: np.ndarray
    cell_inside: np.ndarray
    marks: str

    @property
    def weight(self) -> np.ndarray:
        """The part of each entry divided by the whole of its feature."""
        return self.part / np.asarray(self.whole)[self.feature]


def mark_outputs(name: str, boolean: bool, attrs: Mapping[str, Any], marks: str) -> dict[str, Any]:
    """Return the variables a mark gives, each with the value it counts, or None to carry the mark.

    An area mean gives one variable for each value the mark can take, named from its attributes
    `flag_values` and `flag_meanings` and never from the values that occur, and one variable for a
    true-or-false mark.
    """
    if marks in (CARRY, AGREE):
        return {name: None}
    if boolean:
        return {f"{name}_share": True}
    values, meanings = attrs.get("flag_values"), attrs.get("flag_meanings")
    codes = [] if values is None else np.atleast_1d(values).tolist()
    words = meanings.split() if isinstance(meanings, str) else []
    if not codes or len(codes) != len(words) or len(set(words)) != len(words):
        raise ReductionError(
            f"{name}: a mark of an area mean states the values it can take in `flag_values` and `flag_meanings`, "
            "or is true or false"
        )
    return {f"{name}_{word}_share": code for word, code in zip(words, codes, strict=True)}


def _by_turn(made: Map) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Yield the features that have a k-th entry and those entries, for k from the first."""
    count = np.bincount(made.feature, minlength=len(made.names))
    start = np.cumsum(count) - count
    for turn in range(int(count.max(initial=0))):
        features = np.flatnonzero(count > turn)
        yield features, start[features] + turn


def apply_map(
    made: Map,
    cell: np.ndarray,
    quantities: Mapping[str, tuple[np.ndarray, np.ndarray | None, np.ndarray | None]],
    marks: Mapping[str, tuple[np.ndarray, Mapping[str, Any]]],
    *,
    smallest_share: float,
    steps: Sequence[MethodStep],
) -> dict[str, np.ndarray]:
    """Apply a map to one block of times and return each new variable as (time, feature).

    `cell` is the column of each entry of the map in the arrays, which are (time, cell).
    `quantities` holds for each variable its values, its share of time and its share of area, a
    share being None when it is full. `marks` holds for each mark its values and what
    `mark_outputs` gives for it. `steps` are those behind the values.

    A map that agrees marks counts each cell with its part alone in the mean, while its share of
    area still states how much of each cell was measured. It is refused for a time at which a
    feature has a value and its cells differ in a mark; a cell without a value differs.

    A cell without a value is not measured. A cell wholly inside a feature counts with its part
    times its share of area, and one the feature cuts only where its value may be divided. Each
    quantity gives itself, `{name}_area_share` and `{name}_time_share`. It is missing below the
    smallest share of area and where nothing was measured. A carried mark is that of the cell.
    A share of a mark is taken of the ground measured in every quantity, and is missing where
    none was.
    """
    times = next(iter(quantities.values()))[0].shape[0]
    shape = (times, len(made.names))
    total = np.zeros(len(made.names))
    for features, entries in _by_turn(made):
        total[features] += made.part[entries]
    whole = np.asarray(made.whole, dtype="float64")
    # A feature that the map holds whole is measured whole when each of its cells is.
    whole = np.where(np.abs(total / whole - 1.0) <= _MEASURE_TOLERANCE, total, whole)

    out: dict[str, np.ndarray] = {}
    everywhere = np.ones((times, made.part.size), dtype=bool)
    ground = np.zeros((times, made.part.size))
    for name, (values, time_share, area_share) in quantities.items():
        counts = ~np.isnan(values)
        # Where a value may be cut; a cell wholly inside a feature is not.
        may_cut = divisible("area", time_share, area_share, steps)
        area = None if area_share is None else np.nan_to_num(area_share)
        measured, summed, in_time = np.zeros(shape), np.zeros(shape), np.zeros(shape)
        # The preserved mean counts every cell alike, so what was measured of them is added apart.
        covered = np.zeros(shape) if made.marks == AGREE and area is not None else None
        for features, entries in _by_turn(made):
            at = cell[entries]
            inside = made.cell_inside[entries]
            held = counts[:, at]
            if may_cut is not True:
                held = held & (inside | may_cut[:, at])
            part = np.where(held, made.part[entries], 0.0)
            if area is not None:
                of_area = np.where(inside, area[:, at], 1.0)
                if covered is None:
                    part = part * of_area
                else:
                    covered[:, features] += part * of_area
            ground[:, entries] = part
            measured[:, features] += part
            summed[:, features] += part * np.where(held, values[:, at], 0.0)
            share_of_time = 1.0 if time_share is None else np.nan_to_num(time_share[:, at])
            in_time[:, features] += part * share_of_time
        everywhere &= ground > 0.0
        some = measured > 0.0
        divisor = np.where(some, measured, 1.0)
        area_of_feature = (measured if covered is None else covered) / whole
        enough = some & (area_of_feature >= smallest_share - TOLERANCE)
        dtype = values.dtype if values.dtype.kind == "f" else np.float64
        out[name] = np.where(enough, summed / divisor, np.nan).astype(dtype)
        out[f"{name}_area_share"] = area_of_feature
        out[f"{name}_time_share"] = np.where(some, in_time / divisor, 0.0)

    if not marks:
        return out
    if made.marks == AGREE:
        _agreed(made, cell, [values for values, _, _ in quantities.values()], marks)
    # `ground` is that of the last quantity; a share of a mark needs every quantity to be measured.
    ground = np.where(everywhere, ground, 0.0)
    for name, (values, outputs) in marks.items():
        carried = [output for output, code in outputs.items() if code is None]
        if carried:
            first = np.zeros(len(made.names), dtype=np.int64)
            first[made.feature] = cell
            out[name] = values[:, first]
            continue
        measured = np.zeros(shape)
        for features, entries in _by_turn(made):
            measured[:, features] += ground[:, entries]
        for output, code in outputs.items():
            having = np.zeros(shape)
            for features, entries in _by_turn(made):
                having[:, features] += np.where(values[:, cell[entries]] == code, ground[:, entries], 0.0)
            out[output] = np.where(measured > 0.0, having / np.where(measured > 0.0, measured, 1.0), np.nan)
    return out


def _agreed(
    made: Map,
    cell: np.ndarray,
    values: Sequence[np.ndarray],
    marks: Mapping[str, tuple[np.ndarray, Mapping[str, Any]]],
) -> None:
    """Refuse a time at which a feature has a value and a cell of it lacks one or has another mark."""
    present = np.logical_or.reduce([~np.isnan(value[:, cell]) for value in values])
    for feature in range(len(made.names)):
        entries = made.feature == feature
        held = present[:, entries]
        some = held.any(axis=1)
        if not held[some].all():
            raise ReductionError(_MISALIGNED)
        for mark, _ in marks.values():
            found = mark[:, cell[entries]][some]
            if (found != found[:, :1]).any():
                raise ReductionError(_MISALIGNED)
