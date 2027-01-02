"""Read the products that another product is made from: their records and their values.

One parent file is open at a time, and none is held open: netCDF 4.10 with HDF5 2.2 crashes when a
file that holds text is opened twice while another handle on it is open. No value is decided here.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import dask
import dask.array as da
import numpy as np
import xarray as xr

from hydro_fetch.product.container import BLOCK_BYTES, open_artifact
from hydro_fetch.product.identity import Identity
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.projection import read_parent
from hydro_fetch.resampling.share import ResamplingError

__all__ = ["CARRIED", "STATED", "clean", "fact", "open_parent", "read_cells", "read_records"]

# The physical facts read for each variable, and those a parent's record may state per variable
# and that the new variables take over.
STATED = ("units", "quantity_kind", "timestep", "time_stamp_position")
CARRIED = ("timezone", "crs", "datum")

_READING = threading.Lock()


def fact(value: Any, name: str) -> Any:
    """Return the value for the variable `name` of a fact stated once or per variable."""
    return value.get(name) if isinstance(value, Mapping) else value


def read_records(parents: Sequence[str | Path]) -> list[dict[str, Any]]:
    """Return the fields of each parent's record that a step reads, decoded from their JSON text."""
    names = (*STATED, *CARRIED, "product_class", "retrieved_span")
    found = []
    for path in parents:
        with _READING:
            root = read_parent(path).root
        if root is None or not {*STATED, "product_class", "retrieved_span", "step_list"} <= set(root):
            raise ResamplingError(f"{path}: its record does not tell what it holds")
        facts = {name: json.loads(root[name]) for name in names if name in root}
        identity = Identity.from_fields(root["source_list"], root["step_list"])
        facts["steps"] = identity.steps
        facts["datasets"] = {source.dataset for source in identity.sources}
        facts["versions"] = {(source.dataset, source.version) for source in identity.sources}
        found.append(facts)
    return found


def _block(path: str | Path, name: str, start: int, stop: int) -> np.ndarray:
    """Read one run of time slices of a variable, and close the file again."""
    with _READING, open_artifact(path) as data:
        return data[name].isel(time=slice(start, stop)).values


def _rectangles(rows: np.ndarray, columns: np.ndarray) -> Iterator[np.ndarray]:
    """Yield the cells in groups whose surrounding rectangle holds at most twice as many cells.

    So cells that lie far apart are read apart, and the ground between them is not.
    """
    waiting = [np.arange(rows.size)]
    while waiting:
        group = waiting.pop()
        height, width = np.ptp(rows[group]) + 1, np.ptp(columns[group]) + 1
        if height * width <= 2 * group.size:
            yield group
            continue
        along = (rows if height >= width else columns)[group]
        low = along <= (int(along.min()) + int(along.max())) // 2
        waiting += [group[low], group[~low]]


def read_cells(
    path: str | Path,
    names: Sequence[str],
    times: np.ndarray,
    dims: tuple[str, str],
    cells: tuple[np.ndarray, np.ndarray],
) -> dict[str, np.ndarray]:
    """Read the variables at the time positions `times` and at some cells, each as (time, cell).

    `dims` names the row and column dimensions and `cells` holds the row and column of each cell
    in the file. Little more than these cells is held at once.
    """
    (y, x), (rows, columns) = dims, cells
    span = slice(int(times[0]), int(times[-1]) + 1)
    at = times - times[0]
    groups = list(_rectangles(rows, columns))
    out = {}
    with _READING, open_artifact(path) as data:
        for name in names:
            variable = data[name].variable.transpose("time", y, x)
            found = np.empty((times.size, rows.size), dtype=variable.dtype)
            for group in groups:
                row, column = rows[group], columns[group]
                window = (
                    span,
                    slice(int(row.min()), int(row.max()) + 1),
                    slice(int(column.min()), int(column.max()) + 1),
                )
                values = variable[window].values
                found[:, group] = values[at[:, None], row - row.min(), column - column.min()]
            out[name] = found
    return out


def open_parent(path: str | Path) -> xr.Dataset:
    """Open a parent with its values lazy, in runs of time slices of about one block of bytes.

    The record, in the `hf_` variables, is read apart.
    """
    with _READING, open_artifact(path) as data:
        if "time" not in data.dims:
            raise ResamplingError(f"{path}: it has no time axis")
        steps = data.sizes["time"]
        row = max(
            (v.dtype.itemsize * v.size // max(1, steps) for v in data.data_vars.values() if "time" in v.dims),
            default=1,
        )
        run = max(1, BLOCK_BYTES // max(1, row))
        coords = {name: v.variable.load() for name, v in data.coords.items() if not str(name).startswith("hf_")}
        variables = {}
        for name, v in data.data_vars.items():
            if str(name).startswith("hf_"):
                continue
            if "time" not in v.dims:
                variables[name] = v.variable.load()
                continue
            axis = v.dims.index("time")
            blocks = []
            for start in range(0, steps, run):
                length = min(run, steps - start)
                shape = (*v.shape[:axis], length, *v.shape[axis + 1 :])
                block = dask.delayed(_block, pure=True)(path, name, start, start + length)
                blocks.append(da.from_delayed(block, shape, dtype=v.dtype))
            variables[name] = xr.Variable(v.dims, da.concatenate(blocks, axis=axis), v.attrs, v.encoding)
        return xr.Dataset(variables, coords=coords, attrs=data.attrs)


def clean(array: xr.DataArray, attrs: Mapping[str, Any]) -> xr.DataArray:
    """Return `array` with `attrs` and no physical fact as an attribute, which the record states."""
    out = array.copy(deep=False)
    facts = load_profile().fields_in("physical")
    out.attrs = {key: value for key, value in attrs.items() if key not in facts}
    out.encoding = {}
    return out
