"""Read a derived store by its verdict: which days are lacking, and what can be opened.

A product is reached only through a verdict of :func:`judge`. :func:`missing_days` judges the
derived stores of a request, :func:`held_inputs` describes the product files one verdict names,
and :func:`open_held` opens such a description, after holding it against the verdict again. The
time steps of the held days are kept; values and record are handed on as they are stored.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import rioxarray  # noqa: F401  # registers the .rio accessor
import xarray as xr
from shapely.geometry import shape

from hydro_fetch.acquisition.input import Input, InputDescription, InputError, open_input
from hydro_fetch.product.container import FIELD_PREFIX
from hydro_fetch.product.projection import open_file
from hydro_fetch.product.record import ROOT_ID
from hydro_fetch.product.schema import _time_coordinate
from hydro_fetch.query.project import Store
from hydro_fetch.query.request import Request
from hydro_fetch.query.verdict import Verdict, judge

__all__ = ["held_inputs", "missing_days", "open_held"]

_DERIVED = "derived"
# netCDF-C can crash when one product file is opened and read from several threads at once.
_READING = threading.Lock()


def missing_days(request: Request, label: str, stores: Iterable[Store]) -> tuple[dict[str, Verdict], tuple[str, ...]]:
    """Judge each derived store for the entry ``label``.

    Return the verdicts by store name and, as ISO texts in order, the days no derived store holds.
    Each store is judged over the days and region the readers of the entry ask, margins included,
    so the lacking days can go beyond the entry's own. Stores of another class are left out.
    """
    need = request.needs(label)
    verdicts = {
        store.name: judge(request, label, store.root, need=need) for store in stores if store.store_class == _DERIVED
    }
    lacking = set(request.document["products"]["entries"][label]["days"]["published"])
    held: set[str] = set()
    for verdict in verdicts.values():
        lacking.update(verdict.missing)
        held.update(verdict.held)
    return verdicts, tuple(sorted(lacking - held))


def _named(verdict: Verdict) -> dict[str, list[str]]:
    """Return each product path the verdict names with the days it holds, in order."""
    named: dict[str, list[str]] = {}
    for day, paths in sorted(verdict.held.items()):
        for path in paths:
            named.setdefault(path, []).append(day)
    return named


def held_inputs(verdict: Verdict, request: Request, store: Store) -> tuple[InputDescription, ...]:
    """Return one description for each product file ``verdict`` names in ``store``.

    Each holds the days the verdict gives the file and, for a product on a grid, the rectangle
    around the region the verdict was judged over.
    """
    if store.store_class != _DERIVED:
        raise InputError(f"the store {store.name!r} is not a derived store")
    entry = request.document["products"]["entries"][verdict.label]
    rectangle = None
    if entry["class"] == "grid":
        need = request.needs(verdict.label)
        region = entry["region"] if need is None else need["region"]
        rectangle = shape(region["geometry"]).bounds
    root = Path(store.root)
    descriptions = []
    for path, days in sorted(_named(verdict).items()):
        try:
            product = Path(path).relative_to(root)
        except ValueError:
            raise InputError(f"the verdict names {path!r}, which is not in the store {store.name!r}") from None
        descriptions.append(
            InputDescription(store=store.name, product=product.as_posix(), days=tuple(days), rectangle=rectangle)
        )
    return tuple(descriptions)


def _fact(record: Any, name: str, variables: list[str]) -> set[str]:
    """Return the values the record of a product states for ``name``, once or for each variable."""
    root = next(entity for entity in record["@graph"] if entity["@id"] == ROOT_ID)
    value = json.loads(root[name])
    if isinstance(value, dict):
        return {value[variable] for variable in variables if variable in value}
    return {value}


def _variables(data: xr.Dataset) -> list[str]:
    return [str(name) for name in data.data_vars if not str(name).startswith(FIELD_PREFIX)]


def _keep_days(data: xr.Dataset, record: Any, days: tuple[str, ...]) -> xr.Dataset:
    """Return the time steps of ``data`` that belong to ``days``."""
    variables = _variables(data)
    dims = {_time_coordinate(name, data[name], data) for name in variables} - {None}
    if len(dims) != 1:
        raise InputError(f"a product needs one time coordinate, not {sorted(dims)}")
    (dim,) = dims
    at_end = {position == "interval_end" for position in _fact(record, "time_stamp_position", variables)}
    if len(at_end) != 1:
        raise InputError("the record does not state whether the time stamps are at the end of their interval")
    stamps = data[dim].values
    if at_end.pop():
        # A stamp at 00:00 that ends an interval closes the day before.
        stamps = stamps - np.timedelta64(1, "ns")
    kept = np.flatnonzero(np.isin(stamps.astype("datetime64[D]"), np.array(days, dtype="datetime64[D]")))
    return data if kept.size == data.sizes[dim] else data.isel({dim: kept})


def open_held(verdict: Verdict, description: InputDescription, store: Store) -> Input:
    """Open ``description`` of a product in ``store``, cut to its rectangle and its days.

    The product must be one ``verdict`` names there and each day one it holds; otherwise nothing
    is opened. The caller closes the dataset.
    """
    held: set[str] = set()
    if description.product is not None and description.store == store.name and store.store_class == _DERIVED:
        held.update(_named(verdict).get(str(Path(store.root) / description.product), ()))
    if not description.days or not held.issuperset(description.days):
        raise InputError(
            f"the verdict on {verdict.label!r} does not hold {list(description.days)} of {description.product!r} "
            f"in the store {description.store!r}"
        )

    opened: list[Any] = []

    def reader(path: Path) -> xr.Dataset:
        product = open_file(path)
        opened.append(product)
        data = product.values
        # A product states its coordinate system in its record, which the cut needs on the dataset.
        if description.rectangle is not None and data.rio.crs is None:
            systems = _fact(product.record, "crs", _variables(data))
            if len(systems) != 1:
                raise InputError(f"the record of {path} does not state one coordinate system")
            data = data.rio.write_crs(systems.pop())
        return data

    with _READING:
        try:
            result = open_input(description, stores={store.name: store.root}, reader=reader)
            data = _keep_days(result.data, result.facts, description.days)
        except BaseException:
            for product in opened:
                product.close()
            raise
    # A cut or a selection is a new object; closing it has to close the file.
    data.set_close(opened[0].close)
    return Input(data=data, facts=result.facts)
