"""The description of an input, opening it through the caller's reader, and the cut to a rectangle.

An input is plain data: the name of a store, either an archive and record numbers or the
relative path of a product, the days, and a rectangle in the coordinates of the grid (or
none for data without a grid). ``open_input`` resolves the store root by name, asks the
caller's reader to open the files without reading their values, and cuts the dataset to the
rectangle when one is given.

The cut is the one place where a rectangle is cut. The touched cells are worked out exactly
from the registered grid: the first centre and the step are read back as fractions, every
cell edge is the double nearest to its exact value, and a side of the rectangle touches the
cell beyond an edge exactly when it lies beyond that double. ``rioxarray``'s ``clip_box``
then receives a box a quarter cell inside the first and last touched cells, so rounding can
never add or drop one. For a registered grid without an opened dataset, :func:`touched_cells`
gives the same cells and :func:`cell_bounds` the same edges.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
import rioxarray  # noqa: F401  # registers the .rio accessor
import xarray as xr
from rioxarray.exceptions import MissingSpatialDimensionError

from hydro_fetch.acquisition.records import (
    RetrievalRecord,
    RetrievedFile,
    file_path,
    missing_files,
    read_record,
)
from hydro_fetch.markers import replaces
from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.record import SIDECAR_SUFFIX

__all__ = [
    "Input",
    "InputDescription",
    "InputError",
    "InputFile",
    "OutsideGrid",
    "cell_bounds",
    "cut",
    "open_input",
    "touched_cells",
]

_DESCRIPTION_KEYS = frozenset({"store", "archive", "records", "product", "days", "rectangle"})
_LIMIT = 1_000_000
_TOLERANCE_CELLS = 1e-9
_HALF = Fraction(1, 2)
_QUARTER = Fraction(1, 4)


class InputError(ValueError):
    """An input cannot be described, opened or cut as asked."""


class OutsideGrid(InputError):  # noqa: N818
    """The rectangle lies beside the grid or shares only an edge with it."""


def _check_rectangle(rectangle: Any) -> tuple[float, float, float, float]:
    if isinstance(rectangle, str | bytes):
        raise InputError(f"a rectangle must be west, south, east, north, not {rectangle!r}")
    try:
        items = tuple(rectangle)
    except TypeError:
        raise InputError(f"a rectangle must be west, south, east, north, not {rectangle!r}") from None
    if len(items) != 4:
        raise InputError(f"a rectangle must be west, south, east, north, not {rectangle!r}")
    values: list[float] = []
    for value in items:
        if isinstance(value, bool) or not isinstance(value, int | float | np.integer | np.floating):
            raise InputError(f"a rectangle must hold four numbers, not {rectangle!r}")
        number = float(value)
        if not math.isfinite(number):
            raise InputError(f"a rectangle must hold finite numbers, not {rectangle!r}")
        values.append(number)
    west, south, east, north = values
    if not east > west:
        raise InputError(f"a rectangle must have width: west {west!r} is not less than east {east!r}")
    if not north > south:
        raise InputError(f"a rectangle must have height: south {south!r} is not less than north {north!r}")
    return (west, south, east, north)


def _check_product_path(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise InputError(f"a product path must be a relative path inside the store, not {value!r}")
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise InputError(f"a product path must be a relative path inside the store, not {value!r}")
    return value


def _check_store(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise InputError(f"a store name must be text, not {value!r}")
    if PurePosixPath(value.replace("\\", "/")).is_absolute() or ".." in PurePosixPath(value.replace("\\", "/")).parts:
        raise InputError(f"a store name must not be a path, not {value!r}")
    return value


@dataclass(frozen=True)
class InputDescription:
    """Plain data that names one input: a store, records or a product, the days and a rectangle.

    ``store`` is the name of a store root in the mapping ``open_input`` receives, so the
    description holds no path of a machine. Exactly one of (``archive`` and ``records``) or
    ``product`` (a relative path inside the store) is given. ``records`` are numbers of entries
    of that one archive. ``days`` are day texts as the
    retrieval record holds them, and ``rectangle`` is west, south, east, north in the
    coordinates of the grid, or None for data without a grid.
    """

    store: str
    archive: str | None = None
    records: tuple[int, ...] | None = None
    product: str | None = None
    days: tuple[str, ...] = ()
    rectangle: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        _check_store(self.store)
        days = self.days
        if isinstance(days, str | bytes):
            raise InputError(f"days must be a list of day texts, not {days!r}")
        try:
            days = tuple(days)
        except TypeError:
            raise InputError(f"days must be a list of day texts, not {days!r}") from None
        if not all(isinstance(day, str) for day in days):
            raise InputError("days must all be day texts")
        object.__setattr__(self, "days", days)
        if self.rectangle is not None:
            object.__setattr__(self, "rectangle", _check_rectangle(self.rectangle))
        has_record = self.archive is not None or self.records is not None
        has_product = self.product is not None
        if has_record == has_product:
            raise InputError("an input description names either an archive and record numbers or a product")
        if has_product:
            _check_product_path(self.product)
            return
        if self.archive is None or self.records is None:
            raise InputError("an input description names both an archive and record numbers")
        if not isinstance(self.archive, str) or not self.archive:
            raise InputError(f"an archive must be text, not {self.archive!r}")
        if not isinstance(self.records, list | tuple) or not self.records:
            raise InputError(f"records must be a list of record numbers, not {self.records!r}")
        records = tuple(self.records)
        if any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in records):
            raise InputError(f"a record number must be an integer of at least 1, not {self.records!r}")
        if len(set(records)) != len(records):
            raise InputError(f"a record number is given twice in {self.records!r}")
        object.__setattr__(self, "records", records)

    def to_json(self) -> str:
        """Return the description as canonical JSON text that carries it between processes."""
        return canonical_json(
            {
                "store": self.store,
                "archive": self.archive,
                "records": None if self.records is None else list(self.records),
                "product": self.product,
                "days": list(self.days),
                "rectangle": None if self.rectangle is None else list(self.rectangle),
            }
        )

    @classmethod
    def from_json(cls, text: str | bytes) -> InputDescription:
        """Read back a description written by :meth:`to_json`."""
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise InputError(f"an input description is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise InputError("an input description must be a JSON object")
        unknown = set(data) - _DESCRIPTION_KEYS
        if unknown:
            raise InputError("an input description has unknown keys " + ", ".join(sorted(unknown)))
        if "store" not in data:
            raise InputError("an input description is missing its store")
        try:
            return cls(
                store=data["store"],
                archive=data.get("archive"),
                records=data.get("records"),
                product=data.get("product"),
                days=data.get("days", ()),
                rectangle=data.get("rectangle"),
            )
        except TypeError as exc:
            raise InputError(f"an input description is malformed: {exc}") from exc


@dataclass(frozen=True)
class InputFile:
    """One file of a retrieval record: its facts and its path on this machine."""

    facts: RetrievedFile
    path: Path

    @property
    def local_path(self) -> Path:
        """The path of the file on this machine."""
        return self.path


@dataclass(frozen=True)
class Input:
    """An opened input: the dataset with values not yet read, and its facts."""

    data: Any
    facts: Any


@dataclass(frozen=True)
class _Axis:
    name: str
    first: Fraction
    step: Fraction
    length: int

    def _edges(self, k: int) -> tuple[Fraction, Fraction]:
        a = self.first + (Fraction(k) - _HALF) * self.step
        b = self.first + (Fraction(k) + _HALF) * self.step
        return (a, b) if a <= b else (b, a)

    def _lo(self, k: int) -> float:
        return float(self._edges(k)[0])

    def _hi(self, k: int) -> float:
        return float(self._edges(k)[1])

    def touched(self, low: float, high: float) -> tuple[int, int] | None:
        """Return the first and last touched cell, or None when the interval touches none."""
        if self.step > 0:
            lower = _first_true(self.length, lambda k: self._hi(k) > low)
            upper = _last_true(self.length, lambda k: self._lo(k) < high)
        else:
            lower = _first_true(self.length, lambda k: self._lo(k) < high)
            upper = _last_true(self.length, lambda k: self._hi(k) > low)
        if lower is None or upper is None or lower > upper:
            return None
        return (lower, upper)

    def box(self, first_k: int, last_k: int) -> tuple[float, float]:
        """Return a box a quarter cell inside the first and last touched cells."""
        a = float(self.first + (Fraction(first_k) - _QUARTER) * self.step)
        b = float(self.first + (Fraction(last_k) + _QUARTER) * self.step)
        return (a, b) if a <= b else (b, a)


def _first_true(length: int, predicate: Any) -> int | None:
    """Smallest k in [0, length) where the false-to-true predicate holds, or None."""
    low, high = 0, length
    while low < high:
        mid = (low + high) // 2
        if predicate(mid):
            high = mid
        else:
            low = mid + 1
    return low if low < length else None


def _last_true(length: int, predicate: Any) -> int | None:
    """Largest k in [0, length) where the true-to-false predicate holds, or None."""
    low, high = 0, length
    while low < high:
        mid = (low + high) // 2
        if predicate(mid):
            low = mid + 1
        else:
            high = mid
    return low - 1 if low > 0 else None


def _spatial_dims(data: xr.Dataset | xr.DataArray) -> tuple[Any, Any]:
    try:
        x_dim = data.rio.x_dim
        y_dim = data.rio.y_dim
    except MissingSpatialDimensionError as exc:
        raise InputError(
            "the dataset does not use dimensions that rioxarray recognises; "
            "the reader has to name the spatial dimensions with rio.set_spatial_dims()"
        ) from exc
    for dim in (x_dim, y_dim):
        if dim not in data.coords:
            raise InputError(
                f"the dataset does not state its coordinates for dimension {dim!r}; "
                "the reader has to state the coordinates of the registered grid"
            )
        if data.coords[dim].ndim != 1:
            raise InputError(
                f"the coordinate of dimension {dim!r} must be one-dimensional; "
                "the reader has to state the coordinates of the registered grid"
            )
    return x_dim, y_dim


def _check_grid_marks(data: xr.Dataset | xr.DataArray, x_dim: Any, y_dim: Any) -> None:
    if data.rio.crs is None:
        raise InputError(
            "the dataset does not state its coordinate system; the reader has to write it with rio.write_crs()"
        )
    for dim in (x_dim, y_dim):
        coord = data.coords[dim]
        if coord.dtype != np.float64:
            raise InputError(
                f"the coordinates of dimension {dim!r} are {coord.dtype}, not double precision (float64); "
                "the reader has to state the coordinates of the registered grid in double precision"
            )


def _axis(name: str, values: np.ndarray) -> _Axis:
    if not np.all(np.isfinite(values)):
        raise InputError(
            f"the coordinates of dimension {name!r} hold a value that is not finite; "
            "the reader has to state the coordinates of the registered grid in double precision"
        )
    length = int(values.size)
    if length < 2:
        raise InputError(f"axis {name!r} has fewer than two coordinates, so the registered grid cannot be stated")
    first_double = float(values[0])
    step_double = float(values[1]) - first_double
    first = Fraction(first_double).limit_denominator(_LIMIT)
    step = Fraction(step_double).limit_denominator(_LIMIT)
    if step == 0:
        raise InputError(f"axis {name!r} has no step, so the registered grid cannot be stated")
    expected = float(first) + np.arange(length, dtype=np.float64) * float(step)
    if float(np.max(np.abs(values - expected))) > abs(float(step)) * _TOLERANCE_CELLS:
        raise InputError(
            f"axis {name!r} does not lie on equal steps of the registered grid; "
            "the reader has to state the registered grid"
        )
    return _Axis(name=name, first=first, step=step, length=length)


def _clip_coordinates_only(
    data: xr.Dataset,
    x_dim: Any,
    y_dim: Any,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> xr.Dataset:
    """Cut a dataset that has no data variable by following the same clip_box on its grid."""
    shape = (data.sizes[y_dim], data.sizes[x_dim])
    probe = (
        xr.DataArray(
            np.broadcast_to(np.float64(0.0), shape),
            dims=(y_dim, x_dim),
            coords={y_dim: data.coords[y_dim], x_dim: data.coords[x_dim]},
        )
        .rio.write_crs(data.rio.crs)
        .rio.set_spatial_dims(x_dim=x_dim, y_dim=y_dim)
    )
    clipped = probe.rio.clip_box(
        xmin,
        ymin,
        xmax,
        ymax,
        allow_one_dimensional_raster=True,
        auto_expand=False,
    )
    x_positions = data.indexes[x_dim].get_indexer(clipped[x_dim].values)
    y_positions = data.indexes[y_dim].get_indexer(clipped[y_dim].values)
    return data.isel({x_dim: x_positions, y_dim: y_positions})


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py:50-68",
    pair_id="aorc-box-cut",
)
@replaces(
    "_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py:69-145",
    pair_id="gage-box-cut",
)
@replaces(
    "_old_code_to_refactor/hpc/__utils.py:94-104",
    pair_id="grid-box-cut",
)
@replaces(
    "_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py:208-214",
    pair_id="domain-box-cut",
)
def cut(data: xr.Dataset | xr.DataArray, rectangle: Sequence[float]) -> xr.Dataset | xr.DataArray:
    """Cut ``data`` to the cells touched by ``rectangle`` (west, south, east, north).

    The grid is read back as fractions (first centre and step nearest with a denominator of
    at most 1,000,000), each cell edge is the double nearest to its exact value, and a side
    of the rectangle touches the cell beyond an edge exactly when it lies beyond that double.
    ``rioxarray``'s ``clip_box`` then cuts a box a quarter cell inside the first and last
    touched cells, without growing. A rectangle beside the grid or sharing only an edge
    raises :class:`OutsideGrid`.
    """
    west, south, east, north = _check_rectangle(rectangle)
    if not isinstance(data, xr.Dataset | xr.DataArray):
        raise InputError("the dataset cannot be cut because it is not an xarray Dataset or DataArray")
    x_dim, y_dim = _spatial_dims(data)
    _check_grid_marks(data, x_dim, y_dim)
    x_axis = _axis(x_dim, np.asarray(data.coords[x_dim].values))
    y_axis = _axis(y_dim, np.asarray(data.coords[y_dim].values))
    x_range = x_axis.touched(west, east)
    y_range = y_axis.touched(south, north)
    if x_range is None or y_range is None:
        raise OutsideGrid(f"the rectangle {rectangle!r} lies beside the grid or shares only an edge with it")
    xmin, xmax = x_axis.box(*x_range)
    ymin, ymax = y_axis.box(*y_range)
    if isinstance(data, xr.Dataset) and not data.data_vars:
        return _clip_coordinates_only(data, x_dim, y_dim, xmin, ymin, xmax, ymax)
    return data.rio.clip_box(
        xmin,
        ymin,
        xmax,
        ymax,
        allow_one_dimensional_raster=True,
        auto_expand=False,
    )


def _registered_axis(name: str, edges: tuple[float, float], count: int) -> _Axis:
    low, high = (Fraction(edge).limit_denominator(_LIMIT) for edge in edges)
    step = (high - low) / count
    return _Axis(name=name, first=low + step / 2, step=step, length=count)


def touched_cells(grid: Grid, rectangle: Sequence[float]) -> tuple[tuple[int, int], tuple[int, int]]:
    """Return the cells of a registered grid that ``rectangle`` touches, as :func:`cut` would.

    The result is the first and last column counted from the west, then the first and last row
    counted from the south. A rectangle beside the grid raises :class:`OutsideGrid`.
    """
    west, south, east, north = _check_rectangle(rectangle)
    columns = _registered_axis("x", grid.x, grid.nx).touched(west, east)
    rows = _registered_axis("y", grid.y, grid.ny).touched(south, north)
    if columns is None or rows is None:
        raise OutsideGrid(f"the rectangle {rectangle!r} lies beside the grid or shares only an edge with it")
    return columns, rows


def cell_bounds(grid: Grid, columns: tuple[int, int], rows: tuple[int, int]) -> tuple[float, float, float, float]:
    """Return west, south, east and north of a block of cells of a registered grid.

    ``columns`` and ``rows`` are the first and last cell, counted as :func:`touched_cells` counts
    them. Each side is the double nearest to its exact value, so the block shares an edge exactly
    with the cell beside it and with a rectangle that touches no cell of it.
    """
    x = _registered_axis("x", grid.x, grid.nx)
    y = _registered_axis("y", grid.y, grid.ny)
    return (x._lo(columns[0]), y._lo(rows[0]), x._hi(columns[1]), y._hi(rows[1]))


def _read_sidecar(path: Path) -> Any:
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    try:
        text = sidecar.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"the product at {path} has no readable sidecar at {sidecar}: {exc}") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise InputError(f"the sidecar at {sidecar} is not valid JSON: {exc}") from exc


def open_input(
    description: InputDescription,
    *,
    stores: Mapping[str, str | Path],
    reader: Any,
) -> Input:
    """Open the input ``description`` through ``reader`` and return it, cut to its rectangle.

    For records the files that hold one of the days are handed to ``reader`` as
    :class:`InputFile` values, each with its facts and its local path; a missing file is
    refused with the name of the first one missing, and so are two records that hold one name
    with different content. ``facts`` is then the list of the records. For a product ``reader``
    receives its local path. With a rectangle the dataset is cut by :func:`cut`; without one it is handed
    on as the reader returned it, and none of the grid checks runs. The caller closes the
    dataset.
    """
    if not isinstance(description, InputDescription):
        raise TypeError(f"not an input description: {type(description).__name__}")
    try:
        root = Path(stores[description.store])
    except KeyError:
        raise InputError(f"no store is named {description.store!r}") from None
    if description.product is not None:
        path = root / description.product
        facts = _read_sidecar(path)
        data = reader(path)
    else:
        archive, numbers = description.archive, description.records
        assert archive is not None and numbers is not None  # an InputDescription holds one or the other
        wanted = set(description.days)
        entries: list[RetrievalRecord] = []
        selected: dict[str, RetrievedFile] = {}
        for number in numbers:
            entry = read_record(root, archive, number)
            if not isinstance(entry, RetrievalRecord):
                raise InputError(f"record {number} of archive {archive!r} is not a retrieval record")
            held = tuple(item for item in entry.files if wanted.intersection(item.days))
            missing = missing_files(root, replace(entry, files=held))
            if missing:
                raise InputError(f"the first missing file of record {number} of archive {archive!r} is {missing[0]!r}")
            for item in held:
                if selected.setdefault(item.name, item).sha256 != item.sha256:
                    raise InputError(f"the records of archive {archive!r} differ on the file {item.name!r}")
            entries.append(entry)
        files = tuple(InputFile(facts=item, path=file_path(root, item)) for item in selected.values())
        facts = entries
        data = reader(files)
    if description.rectangle is not None:
        try:
            data = cut(data, description.rectangle)
        except Exception:
            close = getattr(data, "close", None)
            if callable(close):
                close()
            raise
    return Input(data=data, facts=facts)
