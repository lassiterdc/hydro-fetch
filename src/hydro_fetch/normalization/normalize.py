"""One product from a request and the records of its raw store.

``inputs_for`` names the records a product is made from, ``prepare`` is the sequence of steps,
which touches no file, and ``normalize`` keeps a finished product that is equal, or makes it and
writes it through ``product``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

import dask
import numpy as np
import pandas as pd
import xarray as xr
from shapely.geometry import shape

from hydro_fetch.acquisition.input import InputDescription, open_input
from hydro_fetch.acquisition.records import (
    RetrievalRecord,
    RetrievedFile,
    as_data,
    missing_files,
    newest_number,
    read_record,
)
from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError, RetrievalError
from hydro_fetch.markers import replaces
from hydro_fetch.normalization.numbers import whole
from hydro_fetch.normalization.repeats import join
from hydro_fetch.normalization.shape import keep_touched
from hydro_fetch.normalization.sources import Description, describe
from hydro_fetch.normalization.times import expected, place
from hydro_fetch.normalization.values import clean
from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.emit import Artifact, RunContext, emit, origin_from_records
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.names import hold_name
from hydro_fetch.product.options import current_value_versions, load_registry
from hydro_fetch.product.profile import load_profile
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID

if TYPE_CHECKING:
    # The request is read with pydantic, which `prepare` does not need.
    from hydro_fetch.query.request import Request

__all__ = ["Made", "inputs_for", "normalize", "prepare"]

# The blocks a product on a grid is written in. No value depends on them, so they are not recorded.
_BLOCKS = {"time": 10, "latitude": 500, "longitude": 500}
# The coordinate system of a product without a grid.
_STATION_CRS = "EPSG:4326"


@dataclass(frozen=True)
class Made:
    """What `normalize` did under the name: ``state`` is ``made`` or ``kept``."""

    path: Path
    state: str


def _refused(where: str, message: str, value: Any) -> ConfigurationError:
    return ConfigurationError([Problem(where, message, value)])


def _entry_of(request: Request, label: str) -> tuple[Mapping[str, Any], str]:
    """Return an entry that a product can be made from, and its one dataset."""
    entry = request.document["products"]["entries"].get(label)
    if entry is None:
        raise _refused("label", "the request has no such entry", label)
    if entry["steps"] or any("label" in record for record in entry["inputs"]):
        raise _refused(f"products.{label}.steps", "a product is made from a source, without steps", entry["steps"])
    datasets = sorted({record["dataset"] for record in entry["inputs"]})
    if len(datasets) != 1:
        raise _refused(f"products.{label}.datasets", "a product is made from one dataset", datasets)
    return entry, datasets[0]


def _region(request: Request, label: str) -> Mapping[str, Any]:
    """Return the region of a product: what other entries need of it, or the region of its entry."""
    need = request.needs(label)
    return request.document["products"]["entries"][label]["region"] if need is None else need["region"]


def inputs_for(
    request: Request,
    label: str,
    days: Iterable[date],
    *,
    plan: Mapping[str, Any],
    root: str | Path,
    store: str,
) -> InputDescription:
    """Describe the input of a product: the newest record of each unit that holds a day to read.

    The days to read are those of ``Request.reads(label, days)``, which the plan was made with.

    Args:
        request: The resolved request.
        label: The entry of the product.
        days: The days of the product.
        plan: The plan of the retrieval.
        root: The root of the raw store.
        store: The name the description gives that store.

    Raises:
        ConfigurationError: The entry is not one of one dataset without steps.
        RetrievalError: A unit has no record, or no unit holds a day to read.
    """
    entry, dataset = _entry_of(request, label)
    wanted = sorted({day.isoformat() for reads in request.reads(label, days).values() for day in reads.days})
    grid = entry["class"] == "grid"
    # A plan also holds the units of the stations of other entries, which this product does not read.
    areas = None if grid else {f"station {item['id']}" for item in entry["stations"]}
    numbers = []
    for unit in plan["units"]:
        if unit["dataset"] != dataset or not any(day in wanted for item in unit["files"] for day in item["days"]):
            continue
        if areas is not None and not any(item["area"] in areas for item in unit["files"]):
            continue
        number = newest_number(root, dataset, unit["unit"])
        if number is None:
            raise RetrievalError(f"{dataset}: the unit {unit['unit']} has no record; retrieve it")
        numbers.append(number)
    if not numbers:
        raise RetrievalError(f"{dataset}: no unit of the plan holds a day to read of {label}")
    rectangle = shape(_region(request, label)["geometry"]).bounds if grid else None
    return InputDescription(
        store=store, archive=dataset, records=tuple(numbers), days=tuple(wanted), rectangle=rectangle
    )


@replaces(
    "_old_code_to_refactor/local/a1_created_daily_and_monthly_local_mrms_netcdfs.py:11-35",
    pair_id="mrms-joined-files",
)
@replaces(
    "_old_code_to_refactor/hpc/__utils.py:135-152",
    pair_id="mrms-helper-coordinates",
)
@replaces(
    "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:429-651",
    pair_id="mrms-day-rules",
)
def prepare(
    data: xr.Dataset,
    description: Description,
    quantity: str,
    *,
    stamps: np.ndarray,
    lost: Iterable[date],
    geometry: Any,
) -> xr.Dataset:
    """Turn what a reader gives into the values of a product, without reading them.

    The steps are: one record for each time, codes and units, the expected time stamps, the cut to
    the shape, and whole numbers.

    Args:
        data: The variable ``number`` with ``source_file``, as a reader gives it.
        description: The description of the source.
        quantity: The quantity of the dataset, which names the variable of the result.
        stamps: The time stamps of the product, as ``times.expected`` gives them.
        lost: The days accepted as lost.
        geometry: The shape to cut to on the grid of the dataset, or None to cut nothing.

    Raises:
        ProcessingError: Records conflict, a time is not expected or the shape touches no cell;
            when read, a value is refused.
    """
    dataset = load_registry().datasets[description.dataset]
    data, _ = join(data)
    values = clean(data["number"], data["source_file"], description, dataset.quantities[quantity].kind)
    data = data.drop_vars("number").assign({quantity: values})
    data = place(data, stamps, description.time_stamp_position, lost)
    values = data[quantity]
    if geometry is not None:
        values = keep_touched(values, geometry, dataset.grid)
    values = whole(values, data["source_file"], description.step)
    return data.assign({quantity: values}).drop_vars("source_file")


def _chosen_files(
    records: Sequence[RetrievalRecord], days: Iterable[str]
) -> list[tuple[RetrievalRecord, list[RetrievedFile]]]:
    """Return the files of each record that hold one of `days`, each name once, as `open_input` does."""
    wanted = set(days)
    seen: set[str] = set()
    chosen = []
    for record in records:
        files = [item for item in record.files if item.name not in seen and wanted.intersection(item.days)]
        seen.update(item.name for item in files)
        if files:
            chosen.append((record, files))
    return chosen


def _check_days(
    request: Request, label: str, days: Sequence[date], dataset: str, files: Sequence[RetrievedFile]
) -> None:
    """Refuse a day to be read that no file holds and that is not accepted as lost."""
    products = request.document["products"]
    lost = {item["day"] for item in (*products["lost_days"], *products["listed_after"]) if item["dataset"] == dataset}
    for (_, station), reads in request.reads(label, days).items():
        # A file of a station states it as its area.
        held = {day for item in files if station is None or item.area == f"station {station}" for day in item.days}
        lacking = [day.isoformat() for day in reads.days if day.isoformat() not in held | lost]
        if lacking:
            at = "" if station is None else f" at station {station}"
            raise RetrievalError(f"{dataset}{at}: no retrieved file holds the day {', '.join(lacking)}")


@replaces(
    "_old_code_to_refactor/local/a2_create_mrms_vs_gage_csv.py:35-40",
    pair_id="mrms-utc-stamps",
)
@replaces(
    "_old_code_to_refactor/local/a2_create_mrms_vs_gage_csv.py:41-43",
    pair_id="mrms-utc-tables",
)
def _stated_fields(
    entry: Mapping[str, Any],
    description: Description,
    crs: str,
) -> dict[str, Any]:
    """Return the physical facts a product of this entry states."""
    fields = {
        "units": entry["unit"],
        "quantity_kind": entry["kind"]["kind"],
        "timestep": entry["timestep"],
        "timezone": "UTC",
        "crs": crs,
        "time_stamp_position": description.time_stamp_position,
    }
    if entry["class"] != "grid" and entry["datum"] is not None:
        fields["datum"] = entry["datum"]
    return fields


def _difference(
    record: Path,
    entry: Mapping[str, Any],
    source: SourceEntry,
    physical: Mapping[str, Any],
    extent: Mapping[str, Any],
    lost: Sequence[date],
    digests: Mapping[str, str],
) -> str | None:
    """Return what the finished product of `record` differs in from the one to make, or None.

    Marks of source files are not compared.
    """
    try:
        graph = json.loads(record.read_text(encoding="utf-8"))["@graph"]
        root = next(item for item in graph if item["@id"] == ROOT_ID)
        if root.get("conforms_to") != canonical_json(f"{PROFILE_URI}/{load_profile().version}"):
            return "conforms_to"
        grid = entry["class"] == "grid"
        if [item["key"] for item in json.loads(root["source_list"])] != [source.key]:
            return "source"
        facts = {
            "step_list": [],
            "product_class": entry["class"],
            "units": physical["units"],
            "quantity_kind": physical["quantity_kind"],
            "timestep": physical["timestep"],
            "time_stamp_position": physical["time_stamp_position"],
            "crs": physical["crs"],
            "datum": "not applicable" if grid else physical.get("datum"),
        }
        for name, value in facts.items():
            if root.get(name) != (None if value is None else canonical_json(value)):
                return name
        if not grid:
            stations = sorted((item["id"], item["agency"]) for item in entry["stations"])
            agencies = json.loads(root["feature_authority"])
            features = json.loads(root["feature_id"])
            if isinstance(agencies, str):
                agencies = [agencies] * len(features)
            if sorted(zip(features, agencies, strict=True)) != stations:
                return "stations"
        # The horizontal extent and the times are stated alike for what was asked and what is held.
        span = json.loads(canonical_json(extent))
        for name in ("requested_span", "retrieved_span"):
            if json.loads(root[name]) != span:
                return name
        if json.loads(root["lost_days"]) != [{"dataset": source.dataset, "day": day.isoformat()} for day in lost]:
            return "lost_days"
        held = {item["name"]: item["sha256"] for item in graph if item["@id"].startswith("#retrieval-")}
        if held != digests:
            names = sorted(name for name in held.keys() | digests.keys() if held.get(name) != digests.get(name))
            return f"source file {names[0]}"
        versions = current_value_versions((), registry=load_registry())
        if None in versions["shared"]["labels"] or json.loads(root["value_versions"]) != versions:
            return "value_versions"
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
        return f"its record, which cannot be read: {error!r}"
    return None


def normalize(
    request: Request,
    label: str,
    days: Iterable[date],
    target: str | Path,
    *,
    source: InputDescription,
    stores: Mapping[str, str | Path],
    format: str,
    run_context: RunContext,
    replace: bool = False,
    cores: int = 4,
) -> Made:
    """Make the product of `label` for `days` under `target`, or keep the equal one that stands there.

    Args:
        request: The resolved request.
        label: An entry of one dataset without steps.
        days: The days of the product, the first to the last without a gap.
        target: The path of the product.
        source: The input, as `inputs_for` describes it.
        stores: The root of each store by name.
        format: A container format of `product`.
        run_context: The facts of this run.
        replace: Make a product that differs again and keep the old one aside.
        cores: The number of threads of the write.

    Raises:
        ConfigurationError: No product can be made from the entry, `days` is empty or has a gap, or
            another finished product stands under the name and `replace` is false.
        RetrievalError: A day to be read or a raw file is not there.
        ProcessingError: The data makes the product impossible, or it cannot be written.
    """
    entry, dataset = _entry_of(request, label)
    description = describe(dataset)
    if entry["timestep"] in ("P1M", "P1Y") or pd.Timedelta(entry["timestep"]) != pd.Timedelta(description.timestep):
        raise _refused(
            f"products.{label}.timestep", f"the source has the time step {description.timestep}", entry["timestep"]
        )
    days = sorted(set(days))
    # A day left out between the first and the last would read as a day the source lacks.
    if not days or (days[-1] - days[0]).days != len(days) - 1:
        raise _refused(
            "days",
            "the days of a product run from the first to the last without a gap",
            [day.isoformat() for day in days],
        )
    target = Path(target)
    try:
        return _make(
            request,
            label,
            days,
            target,
            entry=entry,
            description=description,
            source=source,
            stores=stores,
            format=format,
            run_context=run_context,
            replace_standing=replace,
            cores=cores,
        )
    except Exception as error:
        # `product` wraps what goes wrong while a file is written; the first cause with a status counts.
        found: BaseException | None = error
        while found is not None:
            if hasattr(found, "exit_status"):
                raise found from found.__cause__
            found = found.__cause__ or found.__context__
        raise ProcessingError(f"{target}: the product cannot be written: {error}") from error


def _make(
    request: Request,
    label: str,
    days: Sequence[date],
    target: Path,
    *,
    entry: Mapping[str, Any],
    description: Description,
    source: InputDescription,
    stores: Mapping[str, str | Path],
    format: str,
    run_context: RunContext,
    replace_standing: bool,
    cores: int,
) -> Made:
    dataset = description.dataset
    grid = load_registry().datasets[dataset].grid
    root = Path(stores[source.store])
    records = [read_record(root, source.archive, number) for number in source.records]
    chosen = _chosen_files(records, source.days)
    files = [item for _, held in chosen for item in held]
    _check_days(request, label, days, dataset, files)

    stamps = expected((days[0], days[-1]), description.timestep, description.time_stamp_position)
    lost = sorted({date.fromisoformat(day) for day in request.lost_days(label).get(dataset, ())}.intersection(days))
    region = _region(request, label)
    # The same extent is asked for and held: the region and the first and last time stamp.
    extent = {
        "valid_time": [f"{np.datetime_as_string(stamp, unit='s')}Z" for stamp in (stamps[0], stamps[-1])],
        "horizontal": dict(region),
    }
    stated = next(item for item in entry["sources"] if item["dataset"] == dataset)
    entry_source = SourceEntry(dataset, stated["version"], stated["arose"])
    physical = _stated_fields(entry, description, _STATION_CRS if grid is None else grid.crs)
    run = str(run_context.volatile.get("run_id") or "normalize")

    with hold_name(target, run, replace=replace_standing) as held:
        if held.standing is not None:
            digests = {item.name: item.sha256 for item in files}
            difference = _difference(held.standing.record, entry, entry_source, physical, extent, lost, digests)
            if difference is None:
                return Made(target, "kept")
            if not replace_standing:
                raise _refused(
                    "product",
                    f"another finished product stands under the name; it differs in {difference}",
                    str(target),
                )
        for record, chosen_files in chosen:
            missing = missing_files(root, replace(record, files=tuple(chosen_files)))
            if missing:
                raise RetrievalError(f"{dataset}: the raw file {missing[0]} is gone; retrieve it again")

        reader = import_module(f"hydro_fetch.normalization.readers.{description.format}")
        stated_by_entry = {key: entry[key] for key in getattr(reader, "ENTRY", ())}
        opened = open_input(
            source,
            stores=stores,
            reader=partial(
                reader.read, description=description, quantity=description.quantity, grid=grid, **stated_by_entry
            ),
        )
        try:
            quantity = description.quantity
            data = prepare(
                opened.data,
                description,
                quantity,
                stamps=stamps,
                lost=lost,
                geometry=None if grid is None else shape(region["geometry"]),
            )
            extension = {}
            if entry["class"] == "grid":
                values = data[quantity]
                data = data.assign({quantity: values.chunk({dim: _BLOCKS[dim] for dim in values.dims})})
            else:
                agencies = {item["id"]: item["agency"] for item in entry["stations"]}
                features = [str(feature) for feature in data["feature"].values]
                named = [agencies[feature] for feature in features]
                extension = {
                    "feature_id": features,
                    "feature_authority": named[0] if len(set(named)) == 1 else named,
                }
            artifact = Artifact(
                data=data,
                path=held,
                product_class=entry["class"],
                format=format,
                extent=extent,
                requested_extent=extent,
                variables=(quantity,),
                physical=physical,
                extension=extension,
            )
            origin = origin_from_records(
                [(as_data(record), [item.name for item in chosen_files]) for record, chosen_files in chosen],
                source=entry_source,
                lost_days={dataset: [day.isoformat() for day in lost]} if lost else {},
            )
            with dask.config.set(num_workers=cores):
                emit(artifact, origin=origin, run_context=run_context)
        finally:
            opened.data.close()
    return Made(target, "made")
