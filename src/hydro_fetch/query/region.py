"""Read a location and a feature file, put shapes on grids, and give feature points and cells.

A location is held in one form of degrees: coordinates rounded to 1e-9 degree, and longitudes moved
by whole turns into the narrowest range that holds the location across the 180-degree line. A file in
a map projection gets corners along its edges before it is turned into degrees.

A buffer in kilometres is laid off on the ground: the union of the location and of circles about
points of its outline every 0.1 degree, each circle of 128 corners drawn around the true circle and
neighbours joined by their convex hull. A buffer in degrees grows the four bounds into a rectangle.
Putting the region on a grid adds corners along its edges when the coordinate systems differ, and
refuses a grid whose cut runs inside the region. Carrying a geometry to another grid follows the
same rules and moves a shape outward by the largest deviation, so the result holds it.

A feature file holds one named shape for each feature. It is checked as a whole: every fault is
named in one refusal, before anything is retrieved.

A shape is put on a grid for its cells and their ground in one way, `placed_on_grid`, so the check
before retrieval and the map of a feature choose the same cells.
"""

from __future__ import annotations

import hashlib
import itertools
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import geopandas
import numpy as np
import pandas
import shapely
from pyproj import CRS, Geod, Transformer
from shapely.errors import GEOSException
from shapely.geometry import LineString, MultiPoint, MultiPolygon, Point, Polygon, box, mapping
from shapely.geometry.base import BaseGeometry

from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.markers import replaces
from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.product.grid import Grid

__all__ = [
    "Buffer",
    "Features",
    "Location",
    "Region",
    "carry",
    "cell_of",
    "cells_of_placed",
    "cells_sharing_ground",
    "check_features",
    "degrees_with_corners",
    "feature_point",
    "location_from",
    "placed_on_grid",
    "read_features",
    "read_location",
    "region_on",
]

_DECIMALS = 9
_CIRCLE_CORNERS = 128
_OUTLINE_STEP_DEGREES = 0.1
_PROJECTED_FILE_STEP_DEGREES = 0.01
_DEGREES_TO_METRES = 111_195.0
_CELL_TOLERANCE = 1e-6
# A shape put on a grid gets a corner at least this often along its edges, as a share of the smaller cell side.
_CORNER_SHARE = 0.1
_QUARTER_DEGREES = 90.0
_SEED_STEP_DEGREES = 0.05
_MAX_SPLITS = 40
# A projection that makes a piece of an edge longer than this many times its ground cannot hold it.
_MAX_STRETCH = 20.0
_CUT_MESSAGE = "the grid is cut inside the region"
_GEOD = Geod(ellps="WGS84")
_KINDS = ("points", "polygon")
_UNITS = ("km", "degrees")


@dataclass(frozen=True)
class Buffer:
    """A distance the location is grown by: kilometres on the ground, or degrees on the bounds."""

    distance: float
    unit: str


@dataclass(frozen=True)
class Location:
    """A location in one form of degrees: its geometry, its kind and the digest of its file."""

    geometry: BaseGeometry
    kind: str
    digest: str


@dataclass(frozen=True)
class Region:
    """A region on a grid: its geometry in the grid's coordinate system and the rule that gave it."""

    geometry: BaseGeometry
    rectangle: tuple[float, float, float, float]
    kind: str
    buffer: Buffer | None
    digest: str
    rule: str


@dataclass(frozen=True)
class Features:
    """The features of a file: names, shapes in degrees, the file's coordinate system and one digest."""

    names: tuple[str, ...]
    shapes: tuple[BaseGeometry, ...]
    crs: str
    named_by: str
    digest: str


# ---------------------------------------------------------------- reading a location


def read_location(path: str | Path, kind: str) -> Location:
    """Read a vector file into one form of degrees and take the digest of the file."""
    source = Path(path)
    frame_of = _frame_reader(source, "location.file")
    digest = _digest_of(source)
    return location_from(frame_of(), kind, digest)


def _frame_reader(source: Path, where: str) -> Callable[[], Any]:
    """Check that a vector file has one readable layer, and return the function that reads it."""
    if not source.exists():
        raise ConfigurationError([Problem(where, "the file does not exist", str(source))])
    layer_names = _layers_of(source)
    if len(layer_names) > 1:
        raise ConfigurationError([Problem(where, "the file has several layers", layer_names)])

    def read() -> Any:
        try:
            return geopandas.read_file(source, layer=layer_names[0]) if layer_names else geopandas.read_file(source)
        except Exception as exc:  # noqa: BLE001 - a file the reader refuses is a configuration problem
            raise ConfigurationError([Problem(where, f"the file could not be read: {exc}", str(source))]) from exc

    return read


@replaces(
    "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py:208-214", pair_id="transposition_domain_rectangle"
)
def location_from(frame: Any, kind: str, digest: str) -> Location:
    """Check a frame in memory, turn it into degrees, and put its longitudes into one range."""
    problems: list[Problem] = []
    if kind not in _KINDS:
        problems.append(Problem("location.kind", "the kind must be points or polygon", kind))
    crs = getattr(frame, "crs", None)
    if crs is None:
        problems.append(Problem("location.crs", "the location has no coordinate system", None))
    geoms = _geometries_of(frame)
    if not geoms:
        problems.append(Problem("location", "the location has no feature", 0))
    geographic = crs is not None and CRS.from_user_input(crs).is_geographic
    for index, geometry in enumerate(geoms):
        where = f"location.feature[{index}]"
        problems.extend(_feature_problems(geometry, kind, geographic, where))
    if problems:
        raise ConfigurationError(problems)

    parsed_crs = CRS.from_user_input(crs)
    degree_geoms = [_to_degrees(geometry, parsed_crs) for geometry in geoms]
    if kind == "points":
        points = [point for geometry in degree_geoms for point in _points_of(geometry)]
        combined: BaseGeometry = points[0] if len(points) == 1 else MultiPoint(points)
    else:
        polygons = [part for geometry in degree_geoms for part in _polygons_of(geometry)]
        combined = polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)
        if _encloses_pole(combined):
            raise ConfigurationError(
                [Problem("location", "the outline encloses a pole and has no one form in degrees", "pole")]
            )
    normalized = _normalize_degrees(combined)
    if kind == "polygon":
        if isinstance(normalized, MultiPolygon):
            normalized = shapely.union_all(normalized)
        if not normalized.is_valid:
            raise ConfigurationError(
                [
                    Problem(
                        "location",
                        "the outline does not form one shape in degrees",
                        shapely.is_valid_reason(normalized),
                    )
                ]
            )
    return Location(geometry=normalized, kind=kind, digest=digest)


def _feature_problems(geometry: Any, kind: str, geographic: bool, where: str) -> list[Problem]:
    if geometry is None or geometry.is_empty:
        return [Problem(where, "the shape is empty", None if geometry is None else geometry.wkt)]
    geom_type = str(geometry.geom_type)
    if geom_type in ("LineString", "MultiLineString", "LinearRing", "GeometryCollection"):
        return [Problem(where, f"the shape is {geom_type}, not {kind}", geom_type)]
    if kind in _KINDS and kind == "points" and geom_type not in ("Point", "MultiPoint"):
        return [Problem(where, f"the shape is {geom_type}, not points", geom_type)]
    if kind in _KINDS and kind == "polygon" and geom_type not in ("Polygon", "MultiPolygon"):
        return [Problem(where, f"the shape is {geom_type}, not a polygon", geom_type)]
    if geom_type in ("Polygon", "MultiPolygon"):
        if not geometry.is_valid:
            return [Problem(where, "the outline crosses itself", shapely.is_valid_reason(geometry))]
        if geographic:
            corners = _long_edge(geometry)
            if corners is not None:
                return [Problem(where, "an edge spans 180 degrees or more", corners)]
    return []


def _layers_of(path: Path) -> list[str]:
    try:
        layers = geopandas.list_layers(path)
    except Exception:  # noqa: BLE001 - a format without layers has one unnamed layer
        return []
    return [str(name) for name in layers["name"]]


def _digest_of(path: Path) -> str:
    digest = hashlib.sha256()
    files = [path]
    if path.suffix.lower() == ".shp":
        files += [_sidecar_of(path, extension) for extension in (".shx", ".dbf", ".prj", ".cpg")]
    for item in files:
        if item.exists():
            digest.update(item.read_bytes())
    return digest.hexdigest()


def _sidecar_of(path: Path, extension: str) -> Path:
    candidate = path.with_suffix(extension)
    if candidate.exists():
        return candidate
    wanted = f"{path.stem}{extension}".lower()
    try:
        entries = list(path.parent.iterdir())
    except OSError:
        return candidate
    for item in entries:
        if item.is_file() and item.name.lower() == wanted:
            return item
    return candidate


def _geometries_of(frame: Any) -> list[Any]:
    if hasattr(frame, "geometry"):
        return list(frame.geometry)
    raise TypeError("a location frame must carry a geometry column")


def _points_of(geometry: Any) -> list[Point]:
    if isinstance(geometry, Point):
        return [geometry]
    if isinstance(geometry, MultiPoint):
        return [point for part in geometry.geoms for point in _points_of(part)]
    return []


def _polygons_of(geometry: Any) -> list[Polygon]:
    if isinstance(geometry, Polygon):
        return [geometry]
    if isinstance(geometry, MultiPolygon):
        return [polygon for part in geometry.geoms for polygon in _polygons_of(part)]
    return []


def _rings(geometry: Any) -> list[list[tuple[float, float]]]:
    if isinstance(geometry, Polygon):
        rings = [[(float(x), float(y)) for x, y in geometry.exterior.coords]]
        rings += [[(float(x), float(y)) for x, y in ring.coords] for ring in geometry.interiors]
        return rings
    if isinstance(geometry, MultiPolygon):
        return [ring for part in geometry.geoms for ring in _rings(part)]
    return []


def _long_edge(geometry: BaseGeometry) -> tuple[tuple[float, float], tuple[float, float]] | None:
    for ring in _rings(geometry):
        for index in range(len(ring) - 1):
            first = ring[index]
            second = ring[index + 1]
            if abs(second[0] - first[0]) >= 180.0:
                return (first, second)
    return None


def _densified(geometry: BaseGeometry, crs: CRS) -> BaseGeometry:
    """Add corners along the edges of an area in a map projection, so its edges can be turned into degrees."""
    if crs.is_geographic or geometry.geom_type not in ("Polygon", "MultiPolygon"):
        return geometry
    factor = crs.axis_info[0].unit_conversion_factor or 1.0
    return shapely.segmentize(geometry, _PROJECTED_FILE_STEP_DEGREES * _DEGREES_TO_METRES / factor)


def _to_degrees(geometry: BaseGeometry, crs: CRS) -> BaseGeometry:
    if geometry.has_z:
        geometry = shapely.force_2d(geometry)
    transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    geometry = _densified(geometry, crs)

    def project(coords: np.ndarray) -> np.ndarray:
        x, y = transformer.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    return shapely.transform(geometry, project)


def _residue(value: float) -> float:
    residue = round(round(value, _DECIMALS) % 360.0, _DECIMALS)
    if residue >= 360.0:
        residue = 0.0
    return 0.0 if residue == 0.0 else residue


def _narrowest_arc(values: Iterable[float]) -> tuple[float, float]:
    residues = sorted({_residue(value) for value in values})
    if len(residues) <= 1:
        return (residues[0] if residues else 0.0), 0.0
    count = len(residues)
    best_gap = -1.0
    best_index = 0
    for index in range(count):
        gap = (residues[(index + 1) % count] - residues[index]) % 360.0
        if gap > best_gap:
            best_gap = gap
            best_index = index
    start = residues[(best_index + 1) % count]
    return start, 360.0 - best_gap


def _encloses_pole(geometry: Any) -> bool:
    """True when a ring's shortest-turn longitude steps add up to a whole turn."""
    for ring in _rings(geometry):
        total = 0.0
        for index in range(len(ring) - 1):
            first = round(ring[index][0], _DECIMALS)
            second = round(ring[index + 1][0], _DECIMALS)
            delta = ((second - first + 180.0) % 360.0) - 180.0
            if delta == -180.0:
                delta = 180.0
            total += delta
        turns = round(total / 360.0)
        if turns != 0 and abs(total - 360.0 * turns) < 1.0:
            return True
    return False


def _polygon_arc(geometry: Any) -> tuple[float, float] | None:
    """Return the narrowest longitude arc that holds every edge, or None when edges cover the circle."""
    intervals: list[tuple[float, float]] = []
    for ring in _rings(geometry):
        for index in range(len(ring) - 1):
            first = round(ring[index][0], _DECIMALS)
            second = round(ring[index + 1][0], _DECIMALS)
            if first == second:
                continue
            delta = ((second - first + 180.0) % 360.0) - 180.0
            if delta == -180.0:
                delta = 180.0
            start = first % 360.0
            end = (start + delta) % 360.0
            if delta > 0.0:
                if start <= end:
                    intervals.append((start, end))
                else:
                    intervals.append((start, 360.0))
                    intervals.append((0.0, end))
            else:
                if end <= start:
                    intervals.append((end, start))
                else:
                    intervals.append((0.0, start))
                    intervals.append((end, 360.0))
    if not intervals:
        return None
    intervals.sort()
    merged: list[list[float]] = []
    for start, end in intervals:
        if end - start <= 1e-12:
            continue
        if merged and start <= merged[-1][1] + 1e-12:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if not merged:
        return None
    count = len(merged)
    best_gap = -1.0
    best_start = merged[0][0]
    for index in range(count):
        following = merged[(index + 1) % count]
        next_start = following[0] + (360.0 if index == count - 1 else 0.0)
        gap = next_start - merged[index][1]
        if gap > best_gap:
            best_gap = gap
            best_start = following[0]
    if best_gap <= 1e-9:
        return None
    return best_start % 360.0, 360.0 - best_gap


def _middle_shift(middle: float) -> float:
    if middle > 180.0:
        return -360.0 * math.ceil((middle - 180.0) / 360.0)
    if middle < -180.0:
        return 360.0 * math.ceil((-180.0 - middle) / 360.0)
    return 0.0


def _normalize_degrees(geometry: Any) -> Any:
    coords = shapely.get_coordinates(geometry)
    if coords.size == 0:
        return geometry
    arc: tuple[float, float] | None = None
    if isinstance(geometry, Polygon | MultiPolygon):
        arc = _polygon_arc(geometry)
    else:
        arc = _narrowest_arc(float(value) for value in coords[:, 0])
    if arc is None:
        rounded = np.round(coords[:, 0], _DECIMALS)
        shift = _middle_shift(0.5 * (float(rounded.min()) + float(rounded.max())))

        def apply_raw(values: np.ndarray) -> np.ndarray:
            x = np.round(values[:, 0], _DECIMALS) + shift
            x = np.round(x, _DECIMALS)
            x = np.where(x == 0.0, 0.0, x)
            y = np.round(values[:, 1], _DECIMALS)
            y = np.where(y == 0.0, 0.0, y)
            return np.column_stack([x, y])

        return shapely.transform(geometry, apply_raw)
    start, _width = arc
    placed = start + np.mod(np.round(coords[:, 0], _DECIMALS) - start, 360.0)
    shift = _middle_shift(0.5 * (float(placed.min()) + float(placed.max())))

    def apply(values: np.ndarray) -> np.ndarray:
        x = np.round(values[:, 0], _DECIMALS)
        y = np.round(values[:, 1], _DECIMALS)
        x = start + np.mod(x - start, 360.0) + shift
        x = np.round(x, _DECIMALS)
        x = np.where(x == 0.0, 0.0, x)
        y = np.where(y == 0.0, 0.0, y)
        return np.column_stack([x, y])

    return shapely.transform(geometry, apply)


# ---------------------------------------------------------------- the buffer


def _buffer_of(value: Any) -> Buffer | None:
    if value is None:
        return None
    where = "location.buffer"
    if isinstance(value, Buffer):
        distance, unit = value.distance, value.unit
    elif isinstance(value, Mapping):
        distance, unit = value.get("distance"), value.get("unit")
    elif hasattr(value, "distance") and hasattr(value, "unit"):
        distance, unit = value.distance, value.unit
    else:
        raise ConfigurationError([Problem(where, "the buffer must give a distance and a unit", value)])
    problems: list[Problem] = []
    if unit is None or (isinstance(unit, str) and not unit.strip()):
        problems.append(Problem(where, "a buffer needs a unit, km or degrees", None))
    elif unit not in _UNITS:
        problems.append(Problem(where, "the buffer unit must be km or degrees", unit))
    parsed_distance: float | None = None
    if isinstance(distance, bool) or not isinstance(distance, int | float):
        problems.append(Problem(where, "the buffer distance must be a number", distance))
    elif not math.isfinite(distance):
        problems.append(Problem(where, "the buffer distance must be finite", distance))
    elif distance < 0:
        problems.append(Problem(where, "the buffer distance is negative", distance))
    else:
        parsed_distance = float(distance)
    if problems or parsed_distance is None:
        raise ConfigurationError(problems)
    return Buffer(distance=parsed_distance, unit=str(unit))


def _buffered(location: Location, buffer: Buffer | None) -> tuple[BaseGeometry, str]:
    geometry = location.geometry
    if buffer is None:
        return geometry, "the location itself, with no buffer"
    if buffer.unit == "degrees":
        amount = buffer.distance
        minx, miny, maxx, maxy = geometry.bounds
        grown = box(minx - amount, miny - amount, maxx + amount, maxy + amount)
        return grown, f"the four bounds of the location grown by {amount:g} degrees, giving a rectangle"
    if buffer.distance == 0.0:
        return geometry, "the location itself, with a buffer of 0 km"
    grown = _kilometre_buffer(geometry, location.kind, buffer.distance * 1000.0)
    rule = (
        f"the location and circles of {buffer.distance:g} km about points of its outline every "
        f"{_OUTLINE_STEP_DEGREES:g} degree, {_CIRCLE_CORNERS} corners each drawn around the true circle, "
        "neighbours joined by their convex hull"
    )
    return grown, rule


def _circle(lon: float, lat: float, metres: float) -> list[tuple[float, float]]:
    radius = metres / math.cos(math.pi / _CIRCLE_CORNERS)
    corners = []
    for index in range(_CIRCLE_CORNERS):
        azimuth = 360.0 * index / _CIRCLE_CORNERS
        x, y, _ = _GEOD.fwd(lon, lat, azimuth, radius)
        offset = ((float(x) - lon + 180.0) % 360.0) - 180.0
        corners.append((lon + offset, float(y)))
    return corners


def _refuse_pole(points: Iterable[tuple[float, float]], metres: float) -> None:
    for lon, lat in points:
        pole_lat = 90.0 if lat >= 0.0 else -90.0
        _, _, distance = _GEOD.inv(lon, lat, lon, pole_lat)
        if distance <= metres:
            raise ConfigurationError([Problem("location.buffer", "the buffer reaches a pole", (lon, lat))])


def _kilometre_buffer(geometry: BaseGeometry, kind: str, metres: float) -> BaseGeometry:
    if kind == "points":
        points = [(float(x), float(y)) for x, y in shapely.get_coordinates(geometry)]
        _refuse_pole(points, metres)
        shapes: list[BaseGeometry] = [geometry]
        shapes += [Polygon(_circle(lon, lat, metres)) for lon, lat in points]
        return shapely.unary_union(shapes)

    dense = shapely.segmentize(geometry, _OUTLINE_STEP_DEGREES)
    rings = [ring[:-1] for ring in _rings(dense)]
    _refuse_pole((point for ring in rings for point in ring), metres)
    cache: dict[tuple[float, float], list[tuple[float, float]]] = {}

    def circle_of(point: tuple[float, float]) -> list[tuple[float, float]]:
        if point not in cache:
            cache[point] = _circle(point[0], point[1], metres)
        return cache[point]

    shapes = [geometry]
    for ring in rings:
        count = len(ring)
        if count == 1:
            shapes.append(Polygon(circle_of(ring[0])))
            continue
        for index in range(count):
            first = ring[index]
            second = ring[(index + 1) % count]
            hull = shapely.convex_hull(MultiPoint(circle_of(first) + circle_of(second)))
            shapes.append(hull)
    return shapely.unary_union(shapes)


# ---------------------------------------------------------------- the region on a grid


def region_on(location: Location, buffer: Any, grid: Grid) -> Region:
    """Grow a location by its buffer and put the result on a grid in the grid's coordinate system."""
    parsed = _buffer_of(buffer)
    if parsed is None and location.kind == "points":
        raise ConfigurationError([Problem("location.buffer", "a location of points needs a buffer", None)])
    grown, buffer_rule = _buffered(location, parsed)
    grid_crs = CRS.from_user_input(grid.crs)
    if grid_crs.is_geographic:
        geometry, rectangle, grid_rule = _place_on_degree_grid(grown, grid)
    else:
        geometry, rectangle, grid_rule = _place_on_projected_grid(grown, grid, grid_crs)
    return Region(
        geometry=geometry,
        rectangle=rectangle,
        kind=location.kind,
        buffer=parsed,
        digest=location.digest,
        rule=f"{buffer_rule}; {grid_rule}",
    )


def _shift_x(geometry: BaseGeometry, shift: float) -> BaseGeometry:
    if shift == 0.0:
        return geometry

    def apply(coords: np.ndarray) -> np.ndarray:
        return np.column_stack([coords[:, 0] + shift, coords[:, 1]])

    return shapely.transform(geometry, apply)


def _place_on_degree_grid(
    geometry: BaseGeometry, grid: Grid
) -> tuple[BaseGeometry, tuple[float, float, float, float], str]:
    minx, miny, maxx, maxy = geometry.bounds
    grid_x0, grid_x1 = grid.x
    grid_y0, grid_y1 = grid.y
    first_turn = math.floor((grid_x0 - maxx) / 360.0) - 1
    last_turn = math.ceil((grid_x1 - minx) / 360.0) + 1
    grid_box = box(grid_x0, grid_y0, grid_x1, grid_y1)
    if isinstance(geometry, Point | MultiPoint):
        coords = shapely.get_coordinates(geometry)
        xs0 = coords[:, 0]
        ys = coords[:, 1]
        interiors: list[int] = []
        touches: list[int] = []
        for turn in range(first_turn, last_turn + 1):
            xs = xs0 + 360.0 * turn
            inside = (xs >= grid_x0) & (xs <= grid_x1) & (ys >= grid_y0) & (ys <= grid_y1)
            if not inside.any():
                continue
            touches.append(turn)
            strictly = (xs > grid_x0) & (xs < grid_x1) & (ys >= grid_y0) & (ys <= grid_y1)
            if strictly.any():
                interiors.append(turn)
        if len(interiors) > 1:
            raise ConfigurationError(
                [
                    Problem(
                        "region",
                        _CUT_MESSAGE,
                        (tuple(float(v) for v in geometry.bounds), [360 * t for t in interiors]),
                    )
                ]
            )
        if interiors:
            turn = interiors[0]
        elif touches:
            touches.sort(key=lambda candidate: (abs(candidate), candidate < 0))
            turn = touches[0]
        else:
            raise ProcessingError("the region does not overlap the grid")
    elif geometry.area > 0.0 and geometry.is_valid:
        hits: list[int] = []
        for turn in range(first_turn, last_turn + 1):
            shifted = _shift_x(geometry, 360.0 * turn)
            if shifted.intersection(grid_box).area > 0.0:
                hits.append(turn)
        if len(hits) > 1:
            raise ConfigurationError(
                [
                    Problem(
                        "region",
                        _CUT_MESSAGE,
                        (tuple(float(v) for v in geometry.bounds), [360 * t for t in hits]),
                    )
                ]
            )
        if not hits:
            raise ProcessingError("the region does not overlap the grid")
        turn = hits[0]
    else:
        holds: list[int] = []
        touches = []
        for turn in range(first_turn, last_turn + 1):
            x0 = minx + 360.0 * turn
            x1 = maxx + 360.0 * turn
            if x1 < grid_x0 or x0 > grid_x1 or maxy < grid_y0 or miny > grid_y1:
                continue
            touches.append(turn)
            if x1 > grid_x0 and x0 < grid_x1:
                holds.append(turn)
        if len(holds) > 1:
            raise ConfigurationError(
                [
                    Problem(
                        "region",
                        _CUT_MESSAGE,
                        (tuple(float(v) for v in geometry.bounds), [360 * t for t in holds]),
                    )
                ]
            )
        if holds:
            turn = holds[0]
        elif touches:
            touches.sort(key=lambda candidate: (abs(candidate), candidate < 0))
            turn = touches[0]
        else:
            raise ProcessingError("the region does not overlap the grid")
    moved = _shift_x(geometry, 360.0 * turn)
    rectangle = tuple(float(value) for value in moved.bounds)
    if turn:
        rule = f"the region in degrees moved by {turn} whole turns onto the grid"
    else:
        rule = "the region in degrees kept where it lies on the grid"
    return moved, (rectangle[0], rectangle[1], rectangle[2], rectangle[3]), rule


def _check_overlap(placed: BaseGeometry, original: BaseGeometry, grid: Grid) -> None:
    """Raise when a geometry placed on a projected grid shares nothing with it."""
    grid_box = box(grid.x[0], grid.y[0], grid.x[1], grid.y[1])
    if isinstance(placed, Point | MultiPoint):
        coords = shapely.get_coordinates(placed)
        inside = (
            (coords[:, 0] >= grid.x[0])
            & (coords[:, 0] <= grid.x[1])
            & (coords[:, 1] >= grid.y[0])
            & (coords[:, 1] <= grid.y[1])
        )
        overlaps = bool(inside.any())
    elif original.area > 0.0 and original.is_valid:
        overlaps = placed.intersection(grid_box).area > 0.0
    else:
        coords = shapely.get_coordinates(placed)
        unique = list(dict.fromkeys((float(x), float(y)) for x, y in coords))
        contact: BaseGeometry = Point(unique[0]) if len(unique) == 1 else LineString(unique)
        overlaps = contact.intersects(grid_box)
    if not overlaps:
        raise ProcessingError("the region does not overlap the grid")


def _project_onto(geometry: BaseGeometry, grid: Grid, grid_crs: CRS) -> tuple[BaseGeometry, float]:
    """Put a geometry in degrees on a projected grid it shares ground with, with the deviation of its edges."""
    projected, max_deviation = _projected(geometry, grid, grid_crs)
    _check_overlap(projected, geometry, grid)
    return projected, max_deviation


def _projected(geometry: BaseGeometry, grid: Grid, grid_crs: CRS) -> tuple[BaseGeometry, float]:
    """Turn a geometry in degrees into the system of a projected grid, with the deviation of its edges."""
    transformer = Transformer.from_crs("EPSG:4326", grid_crs, always_xy=True)
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    tolerance = 0.01 * min(cell_x, cell_y)
    unit_factor = (grid_crs.axis_info[0].unit_conversion_factor or 1.0) if grid_crs.axis_info else 1.0
    if geometry.geom_type in ("Point", "MultiPoint"):
        projected = _project_points(geometry, transformer)
        max_deviation = 0.0
    else:
        projected, max_deviation = _project_polygonal(geometry, transformer, tolerance, unit_factor)
    return projected, max_deviation


def _place_on_projected_grid(
    geometry: BaseGeometry, grid: Grid, grid_crs: CRS
) -> tuple[BaseGeometry, tuple[float, float, float, float], str]:
    projected, max_deviation = _project_onto(geometry, grid, grid_crs)
    minx, miny, maxx, maxy = projected.bounds
    rectangle = (minx - max_deviation, miny - max_deviation, maxx + max_deviation, maxy + max_deviation)
    unit_name = grid_crs.axis_info[0].unit_name if grid_crs.axis_info else "grid units"
    rule = (
        f"corners added along every edge until the middle of each piece lies within a hundredth of a cell "
        f"of its curve in {grid.crs}, and the rectangle moved outward by the largest deviation found "
        f"({max_deviation:.6g} {unit_name})"
    )
    return projected, rectangle, rule


# ---------------------------------------------------------------- carrying a geometry to another grid


def carry(geometry: BaseGeometry, crs: Any, grid: Grid) -> BaseGeometry:
    """Put a geometry given in `crs` on a grid, in the grid's coordinate system, so it holds the original.

    The rules are those of `region_on`. Corners are added along edges that bend, and a shape is moved
    outward by the largest deviation found.
    """
    source = CRS.from_user_input(crs)
    target = CRS.from_user_input(grid.crs)
    if not source.is_geographic:
        if source.equals(target, ignore_axis_order=True):
            _check_overlap(geometry, geometry, grid)
            return geometry
        deviation = _degree_deviation(geometry, source)
        geometry = _normalize_degrees(_to_degrees(geometry, source))
        if not np.isfinite(shapely.get_coordinates(geometry)).all():
            raise ConfigurationError([Problem("region", _CUT_MESSAGE, "a point has no position")])
        if isinstance(geometry, Polygon | MultiPolygon) and _encloses_pole(geometry):
            raise ConfigurationError([Problem("region", _CUT_MESSAGE, "the outline encloses a pole")])
        geometry = _outward(geometry, deviation)
    if target.is_geographic:
        return _place_on_degree_grid(geometry, grid)[0]
    projected, deviation = _project_onto(geometry, grid, target)
    return _outward(projected, deviation)


def _outward(geometry: BaseGeometry, distance: float) -> BaseGeometry:
    # A mitred join holds every point within the distance and keeps the corners of a rectangle.
    return geometry.buffer(distance, join_style="mitre") if distance > 0.0 else geometry


def _degree_deviation(geometry: BaseGeometry, crs: CRS) -> float:
    """Return how far, in degrees, the edges of a projected area leave the chords `_to_degrees` draws."""
    transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    largest = 0.0
    for ring in _rings(_densified(geometry, crs)):
        corners = np.asarray(ring, dtype=float)
        middles = 0.5 * (corners[:-1] + corners[1:])
        x, y = transformer.transform(corners[:, 0], corners[:, 1])
        middle_x, middle_y = transformer.transform(middles[:, 0], middles[:, 1])
        x = np.unwrap(x, period=360.0)
        across = (middle_x - 0.5 * (x[:-1] + x[1:]) + 180.0) % 360.0 - 180.0
        up = middle_y - 0.5 * (y[:-1] + y[1:])
        largest = max(largest, float(np.hypot(across, up).max()))
    return largest


def _project_point(coords: np.ndarray, transformer: Transformer) -> np.ndarray:
    x, y = transformer.transform(coords[:, 0], coords[:, 1])
    out = np.column_stack([x, y])
    if not np.isfinite(out).all():
        raise ConfigurationError([Problem("region", _CUT_MESSAGE, "a point has no position")])
    return out


def _ground_lengths(corners: np.ndarray, unit_factor: float) -> np.ndarray:
    """Return the rough ground length of each edge between corners in degrees, in units of a grid."""
    delta_lon, delta_lat = np.diff(corners, axis=0).T
    mean_lat = np.radians(0.5 * (corners[1:, 1] + corners[:-1, 1]))
    return _DEGREES_TO_METRES * np.hypot(delta_lon * np.cos(mean_lat), delta_lat) / unit_factor


def _project_points(geometry: Any, transformer: Transformer) -> BaseGeometry:
    if isinstance(geometry, Point):
        projected = _project_point(shapely.get_coordinates(geometry), transformer)
        return Point(float(projected[0, 0]), float(projected[0, 1]))
    points = []
    for part in geometry.geoms:
        projected = _project_point(shapely.get_coordinates(part), transformer)
        points.append(Point(float(projected[0, 0]), float(projected[0, 1])))
    return MultiPoint(points)


def _project_polygonal(
    geometry: BaseGeometry, transformer: Transformer, tolerance: float, unit_factor: float
) -> tuple[BaseGeometry, float]:
    polygons = _polygons_of(geometry)
    parts: list[Polygon] = []
    max_deviation = 0.0
    for polygon in polygons:
        exterior = [(float(x), float(y)) for x, y in polygon.exterior.coords]
        shell, shell_deviation = _project_ring(exterior, transformer, tolerance, unit_factor)
        holes = []
        for ring in polygon.interiors:
            interior = [(float(x), float(y)) for x, y in ring.coords]
            hole, hole_deviation = _project_ring(interior, transformer, tolerance, unit_factor)
            holes.append(hole)
            max_deviation = max(max_deviation, hole_deviation)
        parts.append(Polygon(shell, holes))
        max_deviation = max(max_deviation, shell_deviation)
    projected: BaseGeometry = parts[0] if len(parts) == 1 else MultiPolygon(parts)
    return projected, max_deviation


def _seed_ring(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    seeded = [coords[0]]
    for index in range(len(coords) - 1):
        first = coords[index]
        second = coords[index + 1]
        length = math.hypot(second[0] - first[0], second[1] - first[1])
        pieces = max(1, int(math.ceil(length / _SEED_STEP_DEGREES)))
        for piece in range(1, pieces + 1):
            fraction = piece / pieces
            seeded.append((first[0] + (second[0] - first[0]) * fraction, first[1] + (second[1] - first[1]) * fraction))
    return seeded


def _project_ring(
    coords: list[tuple[float, float]], transformer: Transformer, tolerance: float, unit_factor: float
) -> tuple[list[tuple[float, float]], float]:
    current = _seed_ring(coords)
    max_deviation = 0.0
    projected_x = np.zeros(len(current))
    projected_y = np.zeros(len(current))
    for _iteration in range(_MAX_SPLITS):
        array = np.asarray(current, dtype=float)
        x, y = transformer.transform(array[:, 0], array[:, 1])
        if not (np.isfinite(x).all() and np.isfinite(y).all()):
            raise ConfigurationError([Problem("region", _CUT_MESSAGE, "a point has no position")])
        midpoints = 0.5 * (array[:-1] + array[1:])
        mid_x, mid_y = transformer.transform(midpoints[:, 0], midpoints[:, 1])
        if not (np.isfinite(mid_x).all() and np.isfinite(mid_y).all()):
            raise ConfigurationError([Problem("region", _CUT_MESSAGE, "a point has no position")])
        ground = _ground_lengths(array, unit_factor)
        piece = np.hypot(x[1:] - x[:-1], y[1:] - y[:-1])
        chord_mid_x = 0.5 * (x[:-1] + x[1:])
        chord_mid_y = 0.5 * (y[:-1] + y[1:])
        deviation = np.hypot(mid_x - chord_mid_x, mid_y - chord_mid_y)
        cut = (ground > 0.0) & ((deviation > ground) | (piece > _MAX_STRETCH * ground))
        if cut.any() or np.any((ground == 0.0) & (piece > 1e-9)):
            raise ConfigurationError([Problem("region", _CUT_MESSAGE, "a deviation is longer than its piece")])
        max_deviation = float(deviation.max()) if deviation.size else 0.0
        if not (deviation > tolerance).any():
            projected_x, projected_y = x, y
            break
        refined = [current[0]]
        for index in range(len(current) - 1):
            if deviation[index] > tolerance:
                refined.append((float(midpoints[index, 0]), float(midpoints[index, 1])))
            refined.append(current[index + 1])
        current = refined
    else:
        raise ProcessingError("the region's edges did not settle on the grid")
    return list(zip(projected_x.tolist(), projected_y.tolist(), strict=True)), max_deviation


# ---------------------------------------------------------------- the point of a feature and the cell of a point


def _canonical_longitude(lon: float) -> float:
    value = round(lon % 360.0, _DECIMALS)
    if value > 180.0:
        value -= 360.0
    if value == -180.0:
        value = 180.0
    return 0.0 if value == 0.0 else value


def feature_point(geometry: BaseGeometry, crs: Any) -> Point:
    """Return the point of a feature in degrees: the point itself, or the centre of its ground area."""
    source = CRS.from_user_input(crs)
    if geometry is None or geometry.is_empty:
        raise ConfigurationError([Problem("feature", "the feature is empty", None)])
    if isinstance(geometry, Point):
        coords = shapely.get_coordinates(_to_degrees(geometry, source))
        return Point(_canonical_longitude(float(coords[0, 0])), round(float(coords[0, 1]), _DECIMALS))
    if isinstance(geometry, MultiPoint) and len(geometry.geoms) == 1:
        return feature_point(geometry.geoms[0], crs)
    if not isinstance(geometry, Polygon | MultiPolygon):
        raise ConfigurationError(
            [Problem("feature", "the point of a feature needs a point or an area", geometry.geom_type)]
        )

    degrees = _to_degrees(geometry, source)
    if source.is_geographic:
        degrees = shapely.segmentize(degrees, _PROJECTED_FILE_STEP_DEGREES)
    geometry = _normalize_degrees(degrees)
    vertices = [corner for ring in _rings(geometry) for corner in ring[:-1]]
    xs = np.array([corner[0] for corner in vertices])
    ys = np.array([corner[1] for corner in vertices])
    low = float(xs.min())
    high = float(xs.max())
    centre_lon = 0.5 * (low + high)
    lon_rad = np.radians(xs)
    lat_rad = np.radians(ys)
    vector = np.array(
        [
            float((np.cos(lat_rad) * np.cos(lon_rad)).mean()),
            float((np.cos(lat_rad) * np.sin(lon_rad)).mean()),
            float(np.sin(lat_rad).mean()),
        ]
    )
    norm = float(np.linalg.norm(vector))
    if norm > 1e-6:
        candidate = math.degrees(math.atan2(vector[1], vector[0]))
        candidate = low + ((candidate - low) % 360.0)
        lon0 = candidate if candidate <= high + 1e-9 else centre_lon
        lat0 = math.degrees(math.atan2(vector[2], math.hypot(vector[0], vector[1])))
    else:
        lon0 = centre_lon
        lat0 = math.degrees(math.asin(max(-1.0, min(1.0, float(vector[2])))))
    if float(np.abs((xs - lon0 + 180.0) % 360.0 - 180.0).max()) > 179.5:
        lon0 = centre_lon

    def align(values: np.ndarray) -> np.ndarray:
        x = lon0 + (values[:, 0] - lon0 + 180.0) % 360.0 - 180.0
        return np.column_stack([x, values[:, 1]])

    aligned = shapely.transform(geometry, align)
    laea = CRS.from_proj4(f"+proj=laea +lat_0={lat0:.12g} +lon_0={lon0:.12g} +datum=WGS84 +units=m +no_defs")
    forward = Transformer.from_crs("EPSG:4326", laea, always_xy=True)
    inverse = Transformer.from_crs(laea, "EPSG:4326", always_xy=True)

    def project(values: np.ndarray) -> np.ndarray:
        x, y = forward.transform(values[:, 0], values[:, 1])
        return np.column_stack([x, y])

    projected = shapely.transform(aligned, project)
    centroid = projected.centroid
    lon, lat = inverse.transform(centroid.x, centroid.y)
    return Point(_canonical_longitude(float(lon)), round(float(lat), _DECIMALS))


def cell_of(point: Any, grid: Grid) -> tuple[int, int] | None:
    """Return the grid cell that holds a point in degrees, or None outside the grid."""
    lon, lat = _as_lon_lat(point)
    lon = _canonical_longitude(lon)
    grid_crs = CRS.from_user_input(grid.crs)
    if grid_crs.is_geographic:
        cell_x = (grid.x[1] - grid.x[0]) / grid.nx
        x = _choose_turn(lon, grid.x[0], grid.x[1], cell_x)
        if x is None:
            return None
        y = lat
    else:
        transformer = Transformer.from_crs("EPSG:4326", grid_crs, always_xy=True)
        x, y = transformer.transform(lon, lat)
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
    column = _cell_index(x, grid.x[0], grid.x[1], grid.nx)
    row = _cell_index(y, grid.y[0], grid.y[1], grid.ny)
    if column is None or row is None:
        return None
    return column, row


def _as_lon_lat(point: Any) -> tuple[float, float]:
    if isinstance(point, Point):
        return float(point.x), float(point.y)
    if hasattr(point, "geom_type") and point.geom_type == "Point":
        return float(point.x), float(point.y)
    try:
        lon, lat = point
    except (TypeError, ValueError) as exc:
        raise TypeError("a point must be a shapely Point or a pair of longitudes and latitudes") from exc
    return float(lon), float(lat)


def _choose_turn(lon: float, low: float, high: float, cell: float) -> float | None:
    tolerance = _CELL_TOLERANCE * cell
    first = math.ceil((low - tolerance - lon) / 360.0)
    last = math.floor((high + tolerance - lon) / 360.0)
    if first > last:
        return None
    turns = list(range(first, last + 1))
    turns.sort(key=lambda turn: (abs(turn), turn < 0))
    return lon + 360.0 * turns[0]


def _cell_index(value: float, low: float, high: float, count: int) -> int | None:
    cell = (high - low) / count
    tolerance = _CELL_TOLERANCE * cell
    if value < low - tolerance or value > high + tolerance:
        return None
    position = (value - low) / cell
    nearest = round(position)
    if abs(position - nearest) <= _CELL_TOLERANCE:
        position = float(nearest)
    if position < 0.0:
        position = 0.0
    elif position > count:
        position = float(count)
    if position >= count:
        return count - 1
    return int(math.floor(position))


# ---------------------------------------------------------------- a shape on a grid


def _corner_side(grid: Grid) -> float:
    """Return the longest edge, in the units of the grid, between two corners of a shape put on it."""
    return min((grid.x[1] - grid.x[0]) / grid.nx, (grid.y[1] - grid.y[0]) / grid.ny) * _CORNER_SHARE


def degrees_with_corners(shape: BaseGeometry, crs: Any, grid: Grid) -> BaseGeometry:
    """Return a shape given in `crs` in degrees, with corners close enough for the cells of the grid.

    An edge is straight in `crs`, and the corners are added before it is turned into degrees.
    """
    source = CRS.from_user_input(crs)
    target = CRS.from_user_input(grid.crs)
    step = _corner_side(grid)
    if not target.is_geographic:
        step *= (target.axis_info[0].unit_conversion_factor or 1.0) / _DEGREES_TO_METRES
    if source.is_geographic:
        degrees = shapely.force_2d(shape)
        if not source.equals(CRS.from_epsg(4326), ignore_axis_order=True):
            degrees = _to_degrees(degrees, source)
    else:
        factor = source.axis_info[0].unit_conversion_factor or 1.0
        dense = shapely.segmentize(shape, step * _DEGREES_TO_METRES / factor)
        degrees = _normalize_degrees(_to_degrees(dense, source))
    return shapely.segmentize(degrees, step)


def placed_on_grid(shape: BaseGeometry, crs: Any, grid: Grid) -> tuple[BaseGeometry, ...]:
    """Return a shape given in `crs` as the parts that lie on the grid, in the grid's coordinate system.

    The parts share no ground, and corners are added along their edges. On a grid in degrees there is
    one part for each whole turn of longitude at which the shape reaches the grid, so nothing special
    happens at 180 degrees. On a grid in a map projection a shape in degrees that touches a pole is cut
    along the meridians of every quarter turn and along the equator before it is projected, so no part
    reaches both poles, and refused where it holds ground that the projection stretches too far to
    measure. A shape already in the system of a projected grid is used as it is. No part means that the
    shape does not reach the grid.
    """
    source = CRS.from_user_input(crs)
    target = CRS.from_user_input(grid.crs)
    if not target.is_geographic and source.equals(target, ignore_axis_order=True):
        return (shapely.segmentize(shapely.force_2d(shape), _corner_side(grid)),)
    degrees = degrees_with_corners(shape, source, grid)
    min_x, min_y, max_x, max_y = degrees.bounds

    if target.is_geographic:
        first = math.floor((grid.x[0] - max_x) / 360.0) + 1
        last = math.ceil((grid.x[1] - min_x) / 360.0) - 1
        if max_y <= grid.y[0] or min_y >= grid.y[1]:
            return ()
        return tuple(_shift_x(degrees, 360.0 * turn) for turn in range(first, last + 1))

    parts: list[BaseGeometry] = []
    if max_y >= 90.0 - 10.0**-_DECIMALS or min_y <= -90.0 + 10.0**-_DECIMALS:
        transformer = Transformer.from_crs("EPSG:4326", target, always_xy=True)
        unit_factor = target.axis_info[0].unit_conversion_factor or 1.0
        # A pole is one point, so an edge along it has no length, up to rounding.
        slack = 0.01 * _corner_side(grid)

        def project(coords: np.ndarray) -> np.ndarray:
            return _project_point(coords, transformer)

        for quarter, south in itertools.product(
            range(math.floor(min_x / _QUARTER_DEGREES), math.ceil(max_x / _QUARTER_DEGREES)), (-90.0, 0.0)
        ):
            slice_of_globe = box(quarter * _QUARTER_DEGREES, south, (quarter + 1) * _QUARTER_DEGREES, south + 90.0)
            for piece in _polygons_of_any(degrees.intersection(slice_of_globe)):
                projected = shapely.transform(piece, project)
                for ring, placed in zip(shapely.get_rings(piece), shapely.get_rings(projected), strict=True):
                    stretched = np.hypot(*np.diff(shapely.get_coordinates(placed), axis=0).T)
                    ground = _ground_lengths(shapely.get_coordinates(ring), unit_factor)
                    if np.any(stretched > _MAX_STRETCH * ground + slack):
                        raise ConfigurationError(
                            [Problem("region", _CUT_MESSAGE, "the projection stretches an edge too far")]
                        )
                parts.extend(_polygons_of_any(projected if projected.is_valid else shapely.make_valid(projected)))
        return tuple(parts)
    return (_projected(degrees, grid, target)[0],)


def _polygons_of_any(geometry: BaseGeometry) -> list[Polygon]:
    """Return the polygons of a geometry, of a collection too; lines and points have no ground."""
    if isinstance(geometry, Polygon):
        return [] if geometry.is_empty else [geometry]
    return [polygon for part in getattr(geometry, "geoms", ()) for polygon in _polygons_of_any(part)]


def cells_of_placed(parts: Iterable[BaseGeometry], grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Return the columns and rows of the cells the parts of a placed shape share ground with.

    Each cell is named once, in the order of its row and then its column. A cell a part only touches
    along a border is not named.
    """
    found = [np.empty(0, dtype=np.int64)]
    for part in parts:
        columns, rows = _cells_sharing_ground(part, grid)
        found.append(rows.astype(np.int64) * grid.nx + columns)
    rows, columns = np.divmod(np.unique(np.concatenate(found)), grid.nx)
    return columns, rows


def cells_sharing_ground(shape: BaseGeometry, crs: Any, grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Return the columns and rows of the cells of the grid that share ground with a shape given in `crs`."""
    return cells_of_placed(placed_on_grid(shape, crs, grid), grid)


# ---------------------------------------------------------------- the features of a file


def read_features(
    path: str | Path,
    name_column: str,
    named_by: str,
    cells: str,
    grid: Grid,
    region: BaseGeometry,
) -> Features:
    """Read a feature file and refuse it with every fault it has.

    `cells` is the registry fact of the way chosen: `holds_point` needs the cell that holds the point
    of a feature, `shares_ground` every cell of the grid that shares ground with it. `region` is the
    geometry of the extent on `grid`, in the grid's coordinate system.
    """
    source = Path(path)
    frame = _frame_reader(source, "features.file")()
    problems: list[Problem] = []
    crs = None if getattr(frame, "crs", None) is None else CRS.from_user_input(frame.crs)
    if crs is None:
        problems.append(Problem("features.crs", "the file has no coordinate system", str(source)))
    geometries = _geometries_of(frame) if hasattr(frame, "geometry") else [None] * len(frame)
    if not geometries:
        problems.append(Problem("features", "the file has no feature", str(source)))

    names: list[str] | None = None
    if name_column in frame.columns:
        names = ["" if pandas.isna(value) else str(value) for value in frame[name_column]]
    else:
        problems.append(Problem("features.name_column", "the file has no such column", name_column))

    shapes: tuple[BaseGeometry, ...] = ()
    try:
        shapes = check_features(names, geometries, crs, cells, grid, region)
    except ConfigurationError as error:
        problems.extend(error.problems)

    if problems:
        raise ConfigurationError(problems)
    content = [{"name": name, "shape": mapping(shape)} for name, shape in zip(names, shapes, strict=True)]
    return Features(
        names=tuple(names),
        shapes=shapes,
        crs=crs.to_string(),
        named_by=named_by,
        digest=hashlib.sha256(canonical_bytes(content)).hexdigest(),
    )


def check_features(
    names: Sequence[str] | None,
    shapes: Sequence[Any],
    crs: Any,
    cells: str,
    grid: Grid,
    region: BaseGeometry | None = None,
) -> tuple[BaseGeometry, ...]:
    """Check named shapes given in `crs`, and return them in degrees.

    One refusal names every fault: an empty or repeated name, a shape without area, an outline that
    crosses itself, an edge of 180 degrees or more, and a feature that needs no cell of the grid or a
    cell the region does not hold. Without `region` the cells of the whole grid are at hand. Without
    `names` or `crs`, what needs them is left out.
    """
    problems: list[Problem] = []
    if names is not None:
        rows: dict[str, list[int]] = {}
        for index, name in enumerate(names):
            if not name.strip():
                problems.append(Problem(f"features.feature[{index}]", "the name is empty", name))
            else:
                rows.setdefault(name, []).append(index)
        problems.extend(
            Problem("features.name", f"the name occurs {len(found)} times, at features {found}", name)
            for name, found in rows.items()
            if len(found) > 1
        )

    crs = None if crs is None else CRS.from_user_input(crs)
    if region is not None:
        shapely.prepare(region)
    to_degrees = None if crs is None else Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    degree_shapes: list[BaseGeometry] = []
    for index, geometry in enumerate(shapes):
        label = names[index] if names and names[index].strip() else index
        where = f"features.feature[{label}]"
        fault = _shape_fault(geometry, cells, crs)
        if fault is not None:
            problems.append(Problem(where, *fault))
            continue
        if crs is None:
            continue
        if not _has_position(geometry, to_degrees):
            problems.append(Problem(where, "the shape has a corner with no position in degrees", geometry.bounds))
            continue
        try:
            shape = _normalize_degrees(_to_degrees(geometry, crs))
        except GEOSException:
            problems.append(Problem(where, "the shape has a corner with no position in degrees", geometry.bounds))
            continue
        if isinstance(shape, Polygon | MultiPolygon):
            if _encloses_pole(shape):
                problems.append(Problem(where, "the outline encloses a pole and has no one form in degrees", "pole"))
                continue
            if isinstance(shape, MultiPolygon):
                shape = shapely.union_all(shape)
            if not shape.is_valid:
                reason = shapely.is_valid_reason(shape)
                problems.append(Problem(where, "the outline does not form one shape in degrees", reason))
                continue
        degree_shapes.append(shape)
        problems.extend(_cell_problems(where, shape, cells, grid, region))

    if problems:
        raise ConfigurationError(problems)
    return tuple(degree_shapes)


def _has_position(geometry: BaseGeometry, to_degrees: Transformer) -> bool:
    """Tell whether every corner of a shape, as the file holds it, has a position in degrees."""
    corners = shapely.get_coordinates(geometry)
    return bool(np.isfinite(to_degrees.transform(corners[:, 0], corners[:, 1])).all())


def _shape_fault(geometry: Any, cells: str, crs: CRS | None) -> tuple[str, Any] | None:
    """Return what is wrong with the shape of a feature as the file holds it, with the value."""
    if geometry is None or geometry.is_empty:
        return "the shape is empty", None
    kind = str(geometry.geom_type)
    if kind in ("Point", "MultiPoint") and cells == "holds_point":
        if kind == "MultiPoint" and len(geometry.geoms) > 1:
            return "the shape is several points, and a feature has one", len(geometry.geoms)
        return None
    if kind not in ("Polygon", "MultiPolygon") or geometry.convex_hull.area == 0.0:
        return "the shape has no area", kind
    if not geometry.is_valid:
        return "the outline crosses itself", shapely.is_valid_reason(geometry)
    if crs is not None and crs.is_geographic:
        corners = _long_edge(geometry)
        if corners is not None:
            return (
                "an edge spans 180 degrees or more; add a corner on the edge, or cut the shape in two at 180 degrees",
                corners,
            )
    return None


def _cell_problems(
    where: str,
    shape: BaseGeometry,
    cells: str,
    grid: Grid,
    region: BaseGeometry | None,
) -> list[Problem]:
    """Name a feature, given in degrees, that needs no cell of the grid, or a cell the region does not hold."""
    no_cell = [Problem(where, "the feature needs no cell of the grid", grid.crs)]
    if cells == "holds_point":
        cell = cell_of(feature_point(shape, "EPSG:4326"), grid)
        if cell is None:
            return no_cell
        columns, rows = np.array([cell[0]]), np.array([cell[1]])
    else:
        try:
            columns, rows = cells_sharing_ground(shape, "EPSG:4326", grid)
        except ProcessingError as error:
            return [Problem(where, f"the feature needs no cell of the grid: {error}", grid.crs)]
        except ConfigurationError as error:
            return [Problem(where, item.message, item.value) for item in error.problems]
        if not columns.size:
            return no_cell
    if region is None:
        return []
    held = shapely.intersects(region, _cell_boxes(grid, columns, rows))
    if held.all():
        return []
    missing = list(zip(columns[~held].tolist(), rows[~held].tolist(), strict=True))
    message = f"the region does not hold {len(missing)} of the cells (column, row) the feature needs"
    return [Problem(where, message, missing[:5])]


def _cell_boxes(grid: Grid, columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """Return the cells as boxes drawn in by the border tolerance, so a touch of a border shares no ground."""
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    return shapely.box(
        grid.x[0] + (columns + _CELL_TOLERANCE) * cell_x,
        grid.y[0] + (rows + _CELL_TOLERANCE) * cell_y,
        grid.x[0] + (columns + 1 - _CELL_TOLERANCE) * cell_x,
        grid.y[0] + (rows + 1 - _CELL_TOLERANCE) * cell_y,
    )


_CELL_BLOCK = 100_000


def _cells_sharing_ground(shape: BaseGeometry, grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Return the columns and rows of the cells of the grid that share ground with a shape."""
    cell_x = (grid.x[1] - grid.x[0]) / grid.nx
    cell_y = (grid.y[1] - grid.y[0]) / grid.ny
    min_x, min_y, max_x, max_y = shape.bounds
    across = np.arange(
        max(math.floor((min_x - grid.x[0]) / cell_x), 0), min(math.ceil((max_x - grid.x[0]) / cell_x), grid.nx)
    )
    down = np.arange(
        max(math.floor((min_y - grid.y[0]) / cell_y), 0), min(math.ceil((max_y - grid.y[0]) / cell_y), grid.ny)
    )
    shapely.prepare(shape)
    # A block of rows at a time, so the boxes of a large feature are never all held at once.
    step = max(_CELL_BLOCK // max(across.size, 1), 1)
    found_columns, found_rows = [across[:0]], [down[:0]]
    for start in range(0, down.size, step):
        columns, rows = (values.ravel() for values in np.meshgrid(across, down[start : start + step]))
        shares = shapely.intersects(shape, _cell_boxes(grid, columns, rows))
        found_columns.append(columns[shares])
        found_rows.append(rows[shares])
    return np.concatenate(found_columns), np.concatenate(found_rows)
