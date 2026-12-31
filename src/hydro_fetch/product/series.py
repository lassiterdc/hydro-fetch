"""Join products that hold one series in pieces, such as one piece for each day.

Nothing is opened or written here: the pieces are given as datasets and the joined series is
returned as one, to be read further or emitted.
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence

import numpy as np
import xarray as xr

from hydro_fetch.product.container import FIELD_PREFIX

__all__ = ["SeriesError", "join_in_time"]


class SeriesError(ValueError):
    """The pieces do not hold one series."""


def _check_grid(first: xr.Dataset, other: xr.Dataset, along: set[Hashable]) -> None:
    """Refuse `other` when a coordinate or an axis of its grid differs from that of `first`.

    The grid is every coordinate and axis that runs along none of the dimensions in `along`.
    """
    names = {name for data in (first, other) for name, coord in data.coords.items() if not along & set(coord.dims)}
    for name in sorted(names - along, key=str):
        if (
            name not in first.coords
            or name not in other.coords
            or not first[name].variable.equals(other[name].variable)
        ):
            raise SeriesError(f"the grids of the pieces differ in the coordinate {name!r}")
    for name in sorted((set(first.dims) | set(other.dims)) - along, key=str):
        if first.sizes.get(name) != other.sizes.get(name):
            raise SeriesError(f"the grids of the pieces differ in the axis {name!r}")


def join_in_time(pieces: Sequence[xr.Dataset], *, labels: Sequence[Hashable] = (), time: str = "time") -> xr.Dataset:
    """Return the `pieces` of one series joined along `time`, in the order given.

    The pieces hold the same variables on the same grid, with times that only go forward from
    one value to the next. An axis named in `labels` is united: the result holds every label of
    any piece, with missing values where a piece lacks one. Attributes that differ between the
    pieces are left out, and so are the record fields of the pieces, which describe one piece
    only, and how each piece was stored, such as its packing. `SeriesError` refuses anything else.
    """
    if not pieces:
        raise SeriesError("no piece to join")
    pieces = [piece.drop_vars([n for n in piece.variables if str(n).startswith(FIELD_PREFIX)]) for piece in pieces]
    first = pieces[0]
    along = {time, *labels}
    for piece in pieces:
        if time not in piece.dims or time not in piece.coords:
            raise SeriesError(f"a piece has no {time!r} axis with times")
        unlabelled = sorted(str(name) for name in labels if name not in piece.indexes)
        if unlabelled:
            raise SeriesError(f"a piece has no labels on the axis {unlabelled[0]!r}")
        if set(piece.data_vars) != set(first.data_vars):
            raise SeriesError("the pieces hold different variables")
        for name in piece.data_vars:
            if piece[name].attrs.get("units") != first[name].attrs.get("units"):
                raise SeriesError(f"the pieces state different units for the variable {name!r}")
        _check_grid(first, piece, along)
    times = np.concatenate([piece[time].values for piece in pieces])
    if not np.all(times[1:] > times[:-1]):
        raise SeriesError("the times of the pieces repeat or go back")
    try:
        joined = xr.concat(
            pieces,
            dim=time,
            data_vars="minimal",
            coords="minimal",
            compat="equals",
            join="outer",
            combine_attrs="drop_conflicts",
        )
    except ValueError as exc:
        raise SeriesError(f"the pieces cannot be joined: {exc}") from exc
    # The concatenation keeps the storage encoding of the first piece, whose integer type or
    # packing would change the values of the others when the series is written.
    return joined.drop_encoding()
