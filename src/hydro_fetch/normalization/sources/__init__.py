"""The description of each source: how its files are written, checked against the registry.

``{dataset}.yaml`` in this folder describes the files of a dataset. Every description states every
entry, with ``null`` where it does not apply. A dataset whose files are not described yet has
``{dataset}.note.yaml`` instead, which names the plan that will describe them.

A format is a module of ``hydro_fetch.normalization.readers``. It states ``FIELD``, the keys that
prove a field of its files with their types, ``REQUIRED``, the entries that may not be ``null``,
and one function ``read``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from numbers import Real
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import yaml

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.markers import replaces
from hydro_fetch.normalization.grid import centres, wrapped
from hydro_fetch.product.options import SUPPORTED, Registry, load_registry

__all__ = ["Axis", "Description", "NameTime", "Pattern", "check_folder", "describe"]

_FOLDER = Path(__file__).parent
_READERS = "hydro_fetch.normalization.readers"
_POSITIONS = ("instantaneous", "interval_start", "interval_end")
_ENTRIES = (
    "format",
    "quantity",
    "field",
    "unit",
    "to_registered",
    "packed",
    "step",
    "codes",
    "timestep",
    "time_stamp_position",
    "name_time",
    "grid",
    "flags",
)


@dataclass(frozen=True)
class NameTime:
    """Where the time stands in a file name: a pattern with one group, and the form of that group."""

    pattern: str
    format: str


@dataclass(frozen=True)
class Axis:
    """The first cell centre and the step of one axis, as the files state them."""

    first: float
    step: float


@dataclass(frozen=True)
class Pattern:
    """The grid as the files state it, and why it differs from the registered grid."""

    x: Axis
    y: Axis
    difference: str


@dataclass(frozen=True)
class Description:
    """How the files of one dataset are written.

    Attributes:
        dataset: The dataset of the registry.
        format: The reader module that reads the files.
        quantity: The quantity the files hold.
        field: What proves the field, in the keys the format states.
        unit: The unit of the values in the file.
        to_registered: The factor to the registered unit.
        packed: The step that turns the number in the file into a value, or None.
        step: The step the values are stored with, or None for decimal numbers.
        codes: The numbers of the file that stand for no value, each with its meaning.
        timestep: The time step as an ISO 8601 duration.
        time_stamp_position: Where a time stamp stands in its interval.
        name_time: Where the time stands in a file name, or None.
        grid: The grid as the files state it, or None for data without a grid.
        flags: The flags of each mark in their order, or None.
    """

    dataset: str
    format: str
    quantity: str
    field: Mapping[str, Any]
    unit: str
    to_registered: float
    packed: float | None
    step: float | None
    codes: Mapping[float, str]
    timestep: str
    time_stamp_position: str
    name_time: NameTime | None
    grid: Pattern | None
    flags: Mapping[str, tuple[str, ...]] | None


def _is_number(value: Any) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool)


def _is_positive(value: Any) -> bool:
    return _is_number(value) and math.isfinite(value) and value > 0


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _has_keys(value: Any, keys: tuple[str, ...]) -> bool:
    return isinstance(value, Mapping) and set(value) == set(keys)


def _is_duration(value: Any) -> bool:
    if not isinstance(value, str) or not value.startswith("P"):
        return False
    try:
        return pd.Timedelta(value) > pd.Timedelta(0)
    except ValueError:
        return False


def _is_name_time(value: Any) -> bool:
    if value is None:
        return True
    if not _has_keys(value, ("pattern", "format")) or not all(_is_text(item) for item in value.values()):
        return False
    try:
        return re.compile(value["pattern"]).groups == 1
    except re.error:
        return False


def _is_axis(value: Any) -> bool:
    return (
        _has_keys(value, ("first", "step"))
        and all(_is_number(item) and math.isfinite(item) for item in value.values())
        and value["step"] != 0
    )


def _is_grid(value: Any) -> bool:
    return value is None or (
        _has_keys(value, ("x", "y", "difference"))
        and _is_axis(value["x"])
        and _is_axis(value["y"])
        and _is_text(value["difference"])
    )


def _is_flags(value: Any) -> bool:
    return value is None or (
        isinstance(value, Mapping)
        and all(
            _is_text(mark) and isinstance(names, list) and all(_is_text(name) for name in names)
            for mark, names in value.items()
        )
    )


# What each entry has to be, and the text of the refusal. `format` and `field` are checked with the reader.
_FORMS = {
    "quantity": (_is_text, "must be a name"),
    "unit": (_is_text, "must be a unit"),
    "to_registered": (_is_positive, "must be a number above zero"),
    "packed": (lambda value: value is None or _is_positive(value), "must be null or a number above zero"),
    "step": (lambda value: value is None or _is_positive(value), "must be null or a number above zero"),
    "codes": (
        lambda value: isinstance(value, Mapping) and all(_is_number(k) and _is_text(v) for k, v in value.items()),
        "must map each number to its meaning",
    ),
    "timestep": (_is_duration, "must be an ISO 8601 duration above zero"),
    "time_stamp_position": (lambda value: value in _POSITIONS, "must be one of " + ", ".join(_POSITIONS)),
    "name_time": (_is_name_time, "must be null or a pattern with one group and its format"),
    "grid": (_is_grid, "must be null or x and y, each with first and step, and the difference"),
    "flags": (_is_flags, "must be null or the names of the flags for each mark"),
}


def _reader_problems(entries: Mapping[str, Any], problem: Any) -> None:
    """Check `format`, `field` and the entries the reader of the format needs."""
    name = entries["format"]
    if not (isinstance(name, str) and name.isidentifier() and find_spec(f"{_READERS}.{name}")):
        problem("format", "no reader has this name", name)
        return
    reader = import_module(f"{_READERS}.{name}")
    found = entries["field"]
    if not (
        _has_keys(found, tuple(reader.FIELD)) and all(type(found[key]) is kind for key, kind in reader.FIELD.items())
    ):
        wanted = ", ".join(f"{key} ({kind.__name__})" for key, kind in reader.FIELD.items())
        problem("field", f"the format {name} states {wanted}", found)
    for entry in reader.REQUIRED:
        if entries[entry] is None:
            problem(entry, f"the format {name} needs this entry", None)


def _grid_problems(grid_entry: Mapping[str, Any], registered: Any, problem: Any) -> None:
    """Every stated coordinate lies within half a cell of its registered place."""
    for name, places, edges, count in zip(
        ("x", "y"), centres(registered), (registered.x, registered.y), (registered.nx, registered.ny), strict=True
    ):
        first, step = grid_entry[name]["first"], grid_entry[name]["step"]
        stated = first + step * np.arange(count, dtype=np.float64)
        # `places` runs west to east and north to south; put it in the direction of the pattern.
        if (step > 0) != bool(places[-1] >= places[0]):
            places = places[::-1]
        off = stated - places
        if name == "x":
            off = wrapped(off)
        worst = int(np.argmax(np.abs(off)))
        if abs(off[worst]) >= (edges[1] - edges[0]) / count / 2:
            problem(
                "grid",
                f"{name} coordinate {worst} of the pattern is {float(stated[worst])}, half a cell or more from "
                f"its registered place {float(places[worst])}",
                grid_entry[name],
            )


@replaces(
    "_old_code_to_refactor/hpc/__utils.py:153-156",
    pair_id="mrms-file-longitudes",
)
def describe(dataset: str, *, registry: Registry | None = None, folder: str | Path | None = None) -> Description:
    """Return the description of ``dataset``.

    Args:
        dataset: A supported dataset of the registry.
        registry: The registry to check against; the shipped one by default.
        folder: The folder of the descriptions; this folder by default.

    Raises:
        ConfigurationError: The dataset is not supported or has no description, or an entry is
            missing, unknown or contradicts the registry. Each problem names the dataset and entry.
    """
    registry = registry or load_registry()
    folder = _FOLDER if folder is None else Path(folder)
    problems: list[Problem] = []

    def problem(entry: str, message: str, value: Any) -> None:
        problems.append(Problem(f"{dataset}: {entry}", message, value))

    def refuse() -> None:
        if problems:
            raise ConfigurationError(problems)

    registered = registry.datasets.get(dataset)
    if registered is None or registered.state != SUPPORTED:
        problem("dataset", "is not a supported dataset of the registry", dataset)
        refuse()
    path = folder / f"{dataset}.yaml"
    try:
        if not path.is_file():
            note = folder / f"{dataset}.note.yaml"
            plan = yaml.safe_load(note.read_text(encoding="utf-8"))["description_from"] if note.is_file() else None
            message = "the files of this dataset are not described"
            problem("description", message + (f"; the plan {plan} describes them" if plan else ""), str(path))
            refuse()
        entries = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ConfigurationError([Problem(f"{dataset}: description", "cannot be read", str(error))]) from error
    if not isinstance(entries, Mapping):
        problem("description", "must be a mapping of entries", entries)
        refuse()

    for entry in _ENTRIES:
        if entry not in entries:
            problem(entry, "is missing", None)
    for entry in entries:
        if entry not in _ENTRIES:
            problem(str(entry), "is not an entry of a description", entries[entry])
    refuse()
    for entry, (holds, message) in _FORMS.items():
        if not holds(entries[entry]):
            problem(entry, message, entries[entry])
    refuse()
    _reader_problems(entries, problem)
    refuse()

    quantity, position = entries["quantity"], entries["time_stamp_position"]
    if set(registered.quantities) != {quantity}:
        problem("quantity", "the registry states " + ", ".join(registered.quantities), quantity)
    else:
        facts = registered.quantities[quantity]
        if (facts.time == "instant") != (position == "instantaneous"):
            problem("time_stamp_position", f"the registry states values of time {facts.time!r}", position)
        elif facts.closing_file is not None and (facts.closing_file == "next_day") != (position == "interval_end"):
            problem("time_stamp_position", f"the registry states closing_file {facts.closing_file!r}", position)
    grid = entries["grid"]
    if (grid is None) != (registered.grid is None):
        stated = "no grid" if registered.grid is None else "a grid"
        problem("grid", f"the registry states {stated} for this dataset", grid)
    elif grid is not None:
        _grid_problems(grid, registered.grid, problem)
    refuse()

    name_time, flags = entries["name_time"], entries["flags"]
    return Description(
        dataset=dataset,
        format=entries["format"],
        quantity=quantity,
        field=MappingProxyType(dict(entries["field"])),
        unit=entries["unit"],
        to_registered=float(entries["to_registered"]),
        packed=None if entries["packed"] is None else float(entries["packed"]),
        step=None if entries["step"] is None else float(entries["step"]),
        codes=MappingProxyType({float(key): value for key, value in entries["codes"].items()}),
        timestep=entries["timestep"],
        time_stamp_position=position,
        name_time=None if name_time is None else NameTime(**name_time),
        grid=None if grid is None else Pattern(Axis(**grid["x"]), Axis(**grid["y"]), grid["difference"]),
        flags=None if flags is None else MappingProxyType({mark: tuple(names) for mark, names in flags.items()}),
    )


def check_folder(registry: Registry, folder: str | Path) -> list[str]:
    """Return one sentence for each dataset whose files in ``folder`` are not as they have to be.

    A supported dataset has exactly one of a description and a note, and a dataset that is not
    supported has no note.
    """
    folder = Path(folder)
    supported = {name for name, item in registry.datasets.items() if item.state == SUPPORTED}
    notes = {path.name.removesuffix(".note.yaml") for path in folder.glob("*.note.yaml")}
    problems = []
    for name in sorted(supported):
        described = (folder / f"{name}.yaml").is_file()
        if described and name in notes:
            problems.append(f"{name}: has both a description and a note.")
        elif not described and name not in notes:
            problems.append(f"{name}: has neither a description nor a note.")
    problems += [f"{name}: is not a supported dataset and has a note." for name in sorted(notes - supported)]
    return problems
