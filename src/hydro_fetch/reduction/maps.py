"""The ways of making a map: one cell for each feature, and the mean weighted by shared ground.

Each way is one function `f(features, grid, *, crs, **settings) -> Map` and one registry entry under
the decision `cell_to_feature`. The settings are those of the registry entry; they act when a map is
applied, or name the features, so a map does not depend on them. Every feature a way cannot serve is
named in one refusal.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
from shapely.geometry import MultiPolygon, Polygon

from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.markers import replaces
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Features, cell_of, feature_point
from hydro_fetch.reduction.apply import CARRY, SHARE, Map
from hydro_fetch.reduction.ground import ground, whole_ground

__all__ = ["area_mean", "build_map", "one_cell", "shape_ground"]

_NO_CELL = "the feature needs no cell of the grid"


def shape_ground(shape: Any, crs: Any, grid: Grid, where: str, problems: list[Problem]) -> float | None:
    """Return the ground of an area, None for a point, and add to `problems` why it has none."""
    if not isinstance(shape, Polygon | MultiPolygon):
        return None
    try:
        return whole_ground(shape, crs, grid)
    except ProcessingError as error:
        problems.append(Problem(where, f"the ground of the feature cannot be measured: {error}", grid.crs))
    except ConfigurationError as error:
        problems.extend(Problem(where, item.message, item.value) for item in error.problems)
    return None


@replaces("hydro_fetch.reduction.legacy:nearest_cell", pair_id="nearest-cell")
def one_cell(features: Features, grid: Grid, *, crs: Any = "EPSG:4326", **settings: Any) -> Map:
    """Take for each feature the cell that holds its point, or the centre of its area."""
    problems: list[Problem] = []
    points, areas, columns, rows = [], [], [], []
    for name, shape in zip(features.names, features.shapes, strict=True):
        where = f"features.feature[{name}]"
        point = feature_point(shape, crs)
        cell = cell_of(point, grid)
        if cell is None:
            problems.append(Problem(where, _NO_CELL, grid.crs))
            continue
        found = len(problems)
        area = shape_ground(shape, crs, grid, where, problems)
        if len(problems) > found:
            continue
        points.append((point.x, point.y))
        areas.append(area)
        columns.append(cell[0])
        rows.append(cell[1])
    if problems:
        raise ConfigurationError(problems)
    count = len(points)
    return build_map(
        features.names,
        points,
        areas,
        [1.0] * count,
        grid,
        np.arange(count),
        np.array(columns, dtype=np.int64),
        np.array(rows, dtype=np.int64),
        np.ones(count),
        np.ones(count, dtype=bool),
        CARRY,
    )


@replaces("hydro_fetch.reduction.legacy:cell_mean", pair_id="cell-mean")
def area_mean(features: Features, grid: Grid, *, crs: Any = "EPSG:4326", **settings: Any) -> Map:
    """Take for each area every cell that shares ground with it, weighted by that ground."""
    problems: list[Problem] = []
    points, wholes, found = [], [], []
    for name, shape in zip(features.names, features.shapes, strict=True):
        where = f"features.feature[{name}]"
        if not isinstance(shape, Polygon | MultiPolygon):
            problems.append(Problem(where, "the shape has no area", shape.geom_type))
            continue
        try:
            shared = ground(shape, crs, grid)
        except ProcessingError as error:
            problems.append(Problem(where, f"{_NO_CELL}: {error}", grid.crs))
            continue
        except ConfigurationError as error:
            problems.extend(Problem(where, item.message, item.value) for item in error.problems)
            continue
        if not shared.columns.size:
            problems.append(Problem(where, _NO_CELL, grid.crs))
            continue
        point = feature_point(shape, crs)
        points.append((point.x, point.y))
        wholes.append(shared.whole)
        found.append(shared)
    if problems:
        raise ConfigurationError(problems)
    return build_map(
        features.names,
        points,
        wholes,
        wholes,
        grid,
        np.repeat(np.arange(len(found)), [item.columns.size for item in found]),
        np.concatenate([item.columns for item in found]),
        np.concatenate([item.rows for item in found]),
        np.concatenate([item.parts for item in found]),
        np.concatenate([item.inside for item in found]),
        SHARE,
    )


def build_map(
    names: Sequence[str],
    points: list[tuple[float, float]],
    areas: list[float | None],
    whole: list[float],
    grid: Grid,
    feature: np.ndarray,
    column: np.ndarray,
    row: np.ndarray,
    part: np.ndarray,
    cell_inside: np.ndarray,
    marks: str,
) -> Map:
    """Return the map of the entries given, each cell stated by its centre."""
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    return Map(
        names=tuple(names),
        points=tuple(points),
        areas=tuple(areas),
        whole=tuple(whole),
        feature=feature,
        column=column,
        row=row,
        x=grid.x[0] + (column + 0.5) * cell_x,
        y=grid.y[0] + (row + 0.5) * cell_y,
        part=part,
        cell_inside=cell_inside,
        marks=marks,
    )
