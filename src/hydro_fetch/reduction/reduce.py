"""Reduce the gridded products of a run of whole days to one series for each feature, and write it.

No value is decided here: the map is made by the function the step's registry entry names and
applied by `apply_map`. This module reads the parents, checks that they hold what is needed and
writes one product with its map through `product.emit`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import dask
import dask.array as da
import numpy as np
import rioxarray  # noqa: F401  (registers the `rio` accessor)
import xarray as xr
from rioxarray.exceptions import MissingSpatialDimensionError
from shapely.geometry import MultiPoint, MultiPolygon, Point, Polygon, mapping

from hydro_fetch.markers import replaces
from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.product.container import BLOCK_BYTES
from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, RunContext, emit
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import implementation, load_registry
from hydro_fetch.product.record import day_of
from hydro_fetch.query.region import Features, check_features
from hydro_fetch.reduction.apply import Map, ReductionError, apply_map, mark_outputs
from hydro_fetch.resampling.parents import CARRIED, STATED, clean, fact, open_parent, read_cells, read_records
from hydro_fetch.resampling.periods import INSTANT, wanted_periods
from hydro_fetch.resampling.reducers import held_periods

__all__ = ["OWNER", "reduce"]

OWNER = "reduction"
_DECISION = "cell_to_feature"
_SHARES = ("time_share", "area_share")
_DAY_NANOSECONDS = 86_400 * 10**9
# A cell centre may differ from that of the registered grid by this part of a cell.
_ON_GRID = 1e-6


def _checked(step: MethodStep, features: Features, grid: Grid) -> str:
    """Refuse a step of another system and features it cannot serve; return the class of the product."""
    registry = load_registry()
    decision = registry.decisions.get(step.decision)
    if decision is None or step.decision != _DECISION or decision.owner != OWNER:
        raise ReductionError(f"step {step.decision}={step.option} is not a step of {OWNER}")
    wanted = decision.options[step.option].features
    assert wanted is not None  # every way of the decision takes features
    check_features(features.names, features.shapes, "EPSG:4326", wanted.cells, grid)
    content = [
        {"name": name, "shape": mapping(shape)} for name, shape in zip(features.names, features.shapes, strict=True)
    ]
    if hashlib.sha256(canonical_bytes(content)).hexdigest() != step.settings.get(wanted.setting):
        raise ReductionError("the names and shapes of the features are not those of the digest in the step")
    if all(isinstance(shape, Point | MultiPoint) for shape in features.shapes):
        return "time_series"
    if all(isinstance(shape, Polygon | MultiPolygon) for shape in features.shapes):
        return "area_series"
    raise ReductionError("the features mix points and areas; give each kind a product of its own")


def _facts(record: Mapping[str, Any], data: xr.Dataset) -> dict[str, Any]:
    """Return what every parent of one product states alike."""
    variables = {
        str(name): (
            tuple(fact(record.get(key), str(name)) for key in (*STATED, *CARRIED)),
            str(value.dtype),
            value.dims,
            str(value.attrs.get("flag_values")),
            value.attrs.get("flag_meanings"),
        )
        for name, value in data.data_vars.items()
    }
    return {
        "variables": variables,
        "class": record["product_class"],
        "versions": record["versions"],
        "steps": tuple(step.key for step in record["steps"]),
    }


def _split(
    record: Mapping[str, Any], data: xr.Dataset, dims: tuple[str, str]
) -> tuple[list[str], list[str], list[str]]:
    """Return the variables with a kind of quantity, the marks on the grid and those on time alone."""
    kinds = {str(name): fact(record["quantity_kind"], str(name)) for name in data.data_vars}
    quantities = [name for name, kind in kinds.items() if kind != "none"]
    shares = {f"{name}_{share}" for name in quantities for share in _SHARES}
    gridded, timed = [], []
    for name in kinds:
        axes = set(data[name].dims)
        if name in quantities:
            if axes != {"time", *dims}:
                raise ReductionError(f"{name}: its axes are not time and the two of the grid")
            if fact(record.get("timezone"), name) != "UTC":
                raise ReductionError(f"{name}: days follow UTC, and the parents state another time zone")
        elif name in shares:
            continue
        elif axes == {"time", *dims}:
            gridded.append(name)
        elif axes == {"time"}:
            timed.append(name)
        elif axes:
            raise ReductionError(f"{name}: a mark has a time axis, alone or with the two of the grid")
    if not quantities:
        raise ReductionError("no variable of the parents has a kind of quantity")
    return quantities, gridded, timed


def _grid_dims(path: str | Path, data: xr.Dataset) -> tuple[str, str]:
    """Return the names of the row and column dimensions of a parent."""
    for value in data.data_vars.values():
        try:
            dims = (str(value.rio.y_dim), str(value.rio.x_dim))
        except MissingSpatialDimensionError:
            continue
        if all(dim in data.coords for dim in dims):
            return dims
    raise ReductionError(f"{path}: it holds no values on a grid")


def _positions(path: str | Path, coords: np.ndarray, first: float, step: float, needed: np.ndarray) -> np.ndarray:
    """Return where each needed cell of one axis stands in a parent, or -1 where it lacks it."""
    at = (np.asarray(coords, dtype="float64") - first) / step - 0.5
    found = np.rint(at)
    if not np.all(np.abs(at - found) <= _ON_GRID):
        raise ReductionError(f"{path}: its coordinates do not lie on the registered grid")
    place = {int(index): position for position, index in enumerate(found)}
    return np.array([place.get(int(index), -1) for index in needed], dtype=np.int64)


def _expected(timestep: str, position: str, days: Sequence[date]) -> np.ndarray:
    """Return every time stamp of the days, in nanoseconds."""
    runs = wanted_periods(timestep, days)
    stamps = [run.ends if position == "interval_end" else run.starts for run in runs]
    return np.concatenate(stamps).astype("datetime64[ns]")


def _lost(records: Sequence[Mapping[str, Any]], lost_days: Mapping[str, Sequence[Any]]) -> set[date]:
    """Return the days listed for every dataset behind the parents."""
    datasets = set().union(*(record["datasets"] for record in records))
    each = [{day_of(value) for value in lost_days.get(name, ())} for name in datasets]
    return set.intersection(*each) if each else set()


def _numbers(days: Sequence[date] | set[date]) -> np.ndarray:
    return np.array(sorted(days), dtype="datetime64[D]").astype("int64")


def _placed(
    paths: Sequence[str | Path],
    opened: Sequence[xr.Dataset],
    stamps: np.ndarray,
    timestep: str,
    position: str,
    days: Sequence[date],
    lost: set[date],
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return for each parent the positions of its times in it and on the time axis of the product.

    Refused are a day that two parents hold and a day that none holds and that is not listed.
    """
    span = _numbers([days[0] + timedelta(days=n) for n in range((days[1] - days[0]).days + 1)])
    held: set[int] = set()
    placed = []
    for path, data in zip(paths, opened, strict=True):
        times = data["time"].values.astype("datetime64[ns]")
        try:
            starts, _ = held_periods(times, timestep, position)
        except ValueError as exc:
            raise ReductionError(f"{path}: {exc}") from exc
        of_day = starts // _DAY_NANOSECONDS
        mine = set(np.intersect1d(of_day, span).tolist())
        if twice := sorted(held & mine):
            raise ReductionError(f"{path}: the day {np.datetime64(twice[0], 'D')} is held by an earlier parent too")
        held |= mine
        here = np.flatnonzero(np.isin(of_day, span) & ~np.isin(of_day, _numbers(lost)))
        at = np.searchsorted(stamps, times[here])
        placed.append((here, at))
    if missing := sorted(set(span.tolist()) - held - set(_numbers(lost).tolist())):
        raise ReductionError(f"no parent holds the day {np.datetime64(missing[0], 'D')}, which is not listed as lost")
    return placed


def _block(
    sources: Sequence[tuple[str | Path, np.ndarray, np.ndarray, tuple[np.ndarray, np.ndarray]]],
    dims: tuple[str, str],
    made: Map,
    cell: np.ndarray,
    cells: int,
    quantities: Sequence[str],
    shares: Sequence[str],
    marks: Mapping[str, Mapping[str, Any]],
    smallest_share: float,
    steps: tuple[MethodStep, ...],
    dtypes: Mapping[str, np.dtype],
    start: int,
    stop: int,
) -> dict[str, np.ndarray]:
    """Read the needed cells for the times `start` to `stop` of the product and apply the map."""
    read = (*quantities, *shares, *marks)
    given = {name: np.full((stop - start, cells), np.nan) for name in read}
    for path, here, at, index in sources:
        inside = (at >= start) & (at < stop)
        if not inside.any():
            continue
        rows = at[inside] - start
        for name, values in read_cells(path, read, here[inside], dims, index).items():
            given[name][rows] = values
        for name in quantities:
            for share in _SHARES:
                # A parent without a share holds each value in full.
                if f"{name}_{share}" not in shares:
                    given.setdefault(f"{name}_{share}", np.full((stop - start, cells), np.nan))[rows] = 1.0
    empty = np.full((stop - start, cells), np.nan)
    out = apply_map(
        made,
        cell,
        {
            name: (
                given[name],
                given.get(f"{name}_time_share", empty),
                given.get(f"{name}_area_share", empty),
            )
            for name in quantities
        },
        {name: (given[name], outputs) for name, outputs in marks.items()},
        smallest_share=smallest_share,
        steps=steps,
    )
    return {name: out[name].astype(dtype, copy=False) for name, dtype in dtypes.items()}


def _timed(paths: Sequence[str | Path], opened: Sequence[xr.Dataset], placed: Sequence, name: str, count: int) -> Any:
    """Return a mark that holds for whole times on the time axis of the product."""
    out = np.full(count, np.nan)
    for data, (here, at) in zip(opened, placed, strict=True):
        out[at] = data[name].values[here]
    return out


def _as_mark(values: Any, like: xr.DataArray, dims: tuple[str, ...], gaps: bool) -> xr.Variable:
    """Return a carried mark in the form of `like`, the mark of a parent.

    A mark stored as integers keeps that type and states a fill value, and so does a true-or-false
    mark when times are without one.
    """
    stored = np.dtype(like.encoding.get("dtype", like.dtype))
    if like.dtype.kind == "b":
        if not gaps:
            return xr.Variable(dims, values.astype(bool), dict(like.attrs))
        stored = np.dtype("int8")
    if stored.kind not in "iu":
        return xr.Variable(dims, values.astype(like.dtype), dict(like.attrs))
    info = np.iinfo(stored)
    fill = like.encoding.get("_FillValue", info.max if stored.kind == "u" else info.min)
    return xr.Variable(dims, values.astype("float64"), dict(like.attrs), {"dtype": stored, "_FillValue": fill})


@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:261-294",
    pair_id="feature-series",
)
@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:295-299",
    pair_id="feature-series-aorc",
)
@replaces(
    "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py:300-307",
    pair_id="feature-series-mrms",
)
def reduce(
    parents: Sequence[str | Path],
    step: MethodStep,
    features: Features,
    grid: Grid,
    target: str | Path,
    *,
    format: str,
    days: Sequence[date],
    requested_extent: Mapping[str, Any],
    lost_days: Mapping[str, Sequence[Any]],
    run_context: RunContext,
    memory: int,
) -> Path:
    """Write one series for each feature, made from the gridded `parents` over the whole `days`.

    `step` is a step of `cell_to_feature` with its settings, `features` the names and shapes in
    degrees that its digest is taken from, and `grid` the registered grid of the parents. `days`
    is the first and last day of the product. Every time of those days stands on the time axis; a
    day listed in `lost_days` is missing, also when a parent holds it. `memory` is the memory of
    the run in megabytes: a result of at most a quarter of it is loaded before it is written.

    Refused, before a parent is opened, are the faults of the features that `query` refuses, a
    digest that does not fit and points mixed with areas; then parents that lack a needed cell, a
    day that is twice or missing and parents that state different facts.
    """
    if not parents:
        raise ReductionError("a product needs a parent")
    product_class = _checked(step, features, grid)
    made: Map = implementation(step)(features, grid, crs="EPSG:4326", **step.settings)
    records = read_records(parents)
    opened: list[xr.Dataset] = []
    try:
        for path in parents:
            opened.append(open_parent(path))
        first, record = opened[0], records[0]
        stated = _facts(record, first)
        for path, data, other in zip(parents, opened, records, strict=True):
            if _facts(other, data) != stated:
                raise ReductionError(f"{path}: it states other facts than {parents[0]}")
        dims = _grid_dims(parents[0], first)
        quantities, gridded, timed = _split(record, first, dims)
        timestep = {fact(record["timestep"], name) for name in quantities}
        position = {fact(record["time_stamp_position"], name) for name in quantities}
        if len(timestep) > 1 or len(position) > 1:
            raise ReductionError("the variables of the parents have different time axes")
        timestep, position = timestep.pop(), position.pop()

        # The cells the map needs, each once, and where every parent holds them.
        needed, cell = np.unique(made.row.astype(np.int64) * grid.nx + made.column, return_inverse=True)
        rows, columns = np.divmod(needed, grid.nx)
        cell_x = (grid.x[1] - grid.x[0]) / grid.nx
        cell_y = (grid.y[1] - grid.y[0]) / grid.ny
        indices = []
        for path, data in zip(parents, opened, strict=True):
            index = (
                _positions(path, data[dims[0]].values, grid.y[0], cell_y, rows),
                _positions(path, data[dims[1]].values, grid.x[0], cell_x, columns),
            )
            lacking = np.flatnonzero((index[0] < 0) | (index[1] < 0))
            if lacking.size:
                gone = int(lacking[0])
                name = made.names[made.feature[np.flatnonzero(cell == gone)[0]]]
                raise ReductionError(
                    f"{path}: it lacks the cell (column, row) {(int(columns[gone]), int(rows[gone]))} "
                    f"that the feature {name} needs"
                )
            indices.append(index)

        try:
            stamps = _expected(timestep, INSTANT if position == INSTANT else position, days)
        except ValueError as exc:
            raise ReductionError(str(exc)) from exc
        lost = _lost(records, lost_days)
        placed = _placed(parents, opened, stamps, timestep, position, days, lost)
        sources = [(path, here, at, index) for path, (here, at), index in zip(parents, placed, indices, strict=True)]
        gaps = sum(at.size for _, at in placed) < stamps.size

        shares = [f"{name}_{share}" for name in quantities for share in _SHARES if f"{name}_{share}" in first.data_vars]
        marks = {
            name: mark_outputs(name, first[name].dtype.kind == "b", first[name].attrs, made.marks) for name in gridded
        }
        outputs: dict[str, tuple[str, np.dtype]] = {}  # each new variable with its source and type
        for name in quantities:
            dtype = first[name].dtype if first[name].dtype.kind == "f" else np.dtype("float64")
            outputs[name] = (name, dtype)
            for share in ("area_share", "time_share"):
                outputs[f"{name}_{share}"] = (name, np.dtype("float64"))
        for name, found in marks.items():
            for output in found:
                if output in outputs:
                    raise ReductionError(f"{output}: the name of a share of a mark is taken")
                outputs[output] = (name, np.dtype("float64"))

        width = max(needed.size, made.part.size, 1)
        length = max(1, BLOCK_BYTES // (8 * width))
        blocks: dict[str, list[da.Array]] = {output: [] for output in outputs}
        # Held by a partial, so that dask does not walk through what every block shares.
        work = partial(
            _block,
            sources,
            dims,
            made,
            cell,
            needed.size,
            quantities,
            shares,
            marks,
            # The preserved methods have no smallest share: a value needs one measured cell.
            step.settings.get("smallest_share", 0.0),
            record["steps"],
            {output: dtype for output, (_, dtype) in outputs.items()},
        )
        for start in range(0, stamps.size, length):
            stop = min(start + length, stamps.size)
            block = dask.delayed(work)(start, stop)
            for output, (_, dtype) in outputs.items():
                shape = (stop - start, len(made.names))
                blocks[output].append(da.from_delayed(block[output], shape, dtype=dtype))

        axes = ("time", "feature")
        variables: dict[str, xr.Variable | xr.DataArray] = {}
        bases: dict[str, str] = {}
        uses: dict[str, dict[str, str]] = {}
        carried = [name for name, found in marks.items() if None in found.values()]
        for output, (source, _) in outputs.items():
            values = da.concatenate(blocks[output])
            bases[output] = source
            if output in carried:
                # A carried mark is converted to the type of the parents below, block by block.
                variable = _as_mark(values, first[source], axes, gaps)
                uses[output] = {"input": source}
            else:
                attrs = first[source].attrs if output == source else {}
                variable = clean(xr.DataArray(values, dims=axes), attrs).variable
                uses[output] = {"input": source} if output == source else {}
            variables[output] = variable
        for name in timed:
            values = _timed(parents, opened, placed, name, stamps.size)
            variables[name] = _as_mark(values, first[name], ("time",), gaps)
            bases[name] = name
            uses[name] = {"input": name}

        names = np.array(made.names)
        coords: dict[str, Any] = {
            "time": ("time", stamps, dict(first["time"].attrs)),
            "feature": names,
            "longitude": ("feature", np.array([point[0] for point in made.points])),
            "latitude": ("feature", np.array([point[1] for point in made.points])),
            "map_feature": ("map_entry", names[made.feature]),
            "map_x": ("map_entry", made.x, {"crs": grid.crs}),
            "map_y": ("map_entry", made.y, {"crs": grid.crs}),
            "map_weight": ("map_entry", made.weight),
            "map_cell_inside": ("map_entry", made.cell_inside),
        }
        if product_class == "area_series":
            coords["feature_area"] = ("feature", np.array(made.areas, dtype="float64"))
        out = xr.Dataset(variables, coords=coords)

        physical: dict[str, Any] = {}
        for key in STATED:
            values = {}
            for output, source in bases.items():
                value = fact(record[key], source)
                share = output != source
                if share and key == "units":
                    value = "1"
                elif share and key == "quantity_kind":
                    value = "none"
                values[output] = value
            physical[key] = values
        if isinstance(record.get("datum"), Mapping):
            physical["datum"] = {output: record["datum"][source] for output, source in bases.items()}
        physical = {
            key: next(iter(values.values())) if len(set(values.values())) == 1 else values
            for key, values in physical.items()
        }
        # The points of the features are in degrees, whatever the system of the grid.
        physical["crs"] = "EPSG:4326"
        physical["timezone"] = "UTC"

        ends = np.datetime_as_string(stamps[[0, -1]], unit="s")
        extent = {
            "valid_time": [f"{stamp}Z" for stamp in ends],
            "horizontal": record["retrieved_span"]["horizontal"],
        }
        # A result that is not loaded keeps its blocks of one size, which a zarr store needs.
        if out.nbytes <= memory * 10**6 // 4:
            out = out.compute()
        artifact = Artifact(
            out,
            target,
            product_class,
            format,
            extent,
            requested_extent,
            list(variables),
            physical=physical,
            extension={"feature_id": list(made.names), "feature_authority": features.named_by},
        )
        origin = FromParents(
            [ParentArtifact(path) for path in parents],
            (replace(step, produces=tuple(variables), uses=uses),),
            lost_days,
        )
        return emit(artifact, origin=origin, run_context=run_context)
    finally:
        for data in opened:
            data.close()
