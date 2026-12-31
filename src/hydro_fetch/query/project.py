"""Read a project's files into one checked configuration, with its resolved paths and stores.

A project is found by its domain and project name inside the estate, and the machine file is found
by its machine id. The YAML reader keeps dates as text and refuses a key that stands twice in one
mapping, so the model names every date and duplicate fault together with the rest. Problems of the
model, the store list, the machine file and the referenced files join one message.

The look-ups give the datasets, stations and days to look up before anything is resolved.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from pydantic import ValidationError

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.options import Registry, load_registry
from hydro_fetch.query.config import FetchConfig, NamedPeriodTable, PointsLocation, PolygonLocation, ProductEntry
from hydro_fetch.query.entries import Preserved

__all__ = [
    "Lookup",
    "Paths",
    "Project",
    "Store",
    "load_project",
    "lookups",
]

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_RAW_CLASS = "raw-retrieval"
_STORE_CLASSES = ("raw-retrieval", "derived")
_TIMESTAMP_TAG = "tag:yaml.org,2002:timestamp"

_NO_TIMESTAMP_RESOLVERS = {
    first: [entry for entry in entries if entry[0] != _TIMESTAMP_TAG]
    for first, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


class _StrictLoader(yaml.SafeLoader):
    """A safe loader that leaves dates as text, so the model parses every one of them."""

    yaml_implicit_resolvers = _NO_TIMESTAMP_RESOLVERS


class Store(NamedTuple):
    """One store of the store list, with the class it has there and its root on this machine."""

    name: str
    store_class: str
    root: Path


class Paths(NamedTuple):
    """The project's file paths resolved against the project folder."""

    folder: Path
    location: Path | None
    features: dict[str, Path]
    stores_file: Path | None


class Project(NamedTuple):
    """A checked project: its configuration, resolved paths, stores and tables of named periods by stated path.

    With `preserved`, the configuration holds the preserved steps in place of the paired ones.
    """

    config: FetchConfig
    paths: Paths
    stores: tuple[Store, ...]
    period_tables: dict[str, NamedPeriodTable]
    preserved: Preserved | None = None

    @property
    def location(self) -> Path | None:
        """The resolved path of the location file, when the project names one."""
        return self.paths.location

    @property
    def features(self) -> dict[str, Path]:
        """The resolved path of each product entry's feature file, by entry label."""
        return self.paths.features


class Lookup(NamedTuple):
    """One dataset and station to look up, with the open or stated first and last day."""

    dataset: str
    station: str | None
    first: date | None
    last: date | None


def _key_path(path: tuple[str, ...], key: str) -> str:
    return ".".join((*path, key)) if path else key


def _duplicate_problems(
    loader: yaml.SafeLoader,
    node: yaml.Node,
    path: tuple[str, ...],
    file_suffix: str = "",
) -> list[Problem]:
    """Return one problem for each key that stands twice in one mapping of the node tree."""
    problems: list[Problem] = []
    if isinstance(node, yaml.MappingNode):
        seen: set[Any] = set()
        for key_node, value_node in node.value:
            text = "?"
            key: Any = None
            if isinstance(key_node, yaml.ScalarNode):
                try:
                    key = loader.construct_object(key_node, deep=True)
                except Exception:  # noqa: BLE001 - a key the constructor refuses is reported by the constructor
                    key = key_node.value
                text = str(key)
            if key is not None:
                try:
                    duplicate = key in seen
                except TypeError:
                    duplicate = False
                if duplicate:
                    problems.append(
                        Problem(
                            _key_path(path, text),
                            f"the key stands twice in one mapping{file_suffix}",
                            key,
                        )
                    )
                else:
                    with contextlib.suppress(TypeError):
                        seen.add(key)
            problems.extend(_duplicate_problems(loader, value_node, (*path, text), file_suffix))
    elif isinstance(node, yaml.SequenceNode):
        for index, item in enumerate(node.value):
            problems.extend(_duplicate_problems(loader, item, (*path, str(index)), file_suffix))
    return problems


def _load_yaml(
    path: Path,
    where: str,
    problems: list[Problem],
    *,
    key_prefix: tuple[str, ...] = (),
    name_file: bool = False,
) -> tuple[bool, Any]:
    """Read one YAML file, joining its syntax and duplicate-key problems."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(Problem(where, f"the file could not be read: {exc}", str(path)))
        return False, None
    try:
        loader = _StrictLoader(text)
        try:
            node = loader.get_single_node()
            if node is None:
                return True, None
            file_suffix = f" in {path}" if name_file else ""
            problems.extend(_duplicate_problems(loader, node, key_prefix, file_suffix))
            return True, loader.construct_document(node)
        finally:
            loader.dispose()
    except yaml.YAMLError as exc:
        problems.append(Problem(where, f"the file is not valid YAML: {exc}", str(path)))
        return False, None


def _model_problems(error: ValidationError) -> list[Problem]:
    """Turn the model's validation errors into problems at their places."""
    problems: list[Problem] = []
    for item in error.errors():
        loc = ".".join(str(part) for part in item["loc"])
        message = item["msg"]
        if message.startswith("Value error, "):
            message = message[len("Value error, ") :]
        problems.append(Problem(loc or "fetch.yaml", message, item.get("input")))
    return problems


def _resolve(folder: Path, value: str) -> Path:
    """Resolve a path stated in fetch.yaml against the project folder."""
    path = Path(value)
    return path if path.is_absolute() else folder / path


def _file_problems(raw: Mapping[str, Any], folder: Path, problems: list[Problem]) -> None:
    """Name each location or feature file that does not exist."""
    location = raw.get("location")
    if isinstance(location, Mapping):
        for key in ("points", "polygon"):
            value = location.get(key)
            if isinstance(value, str):
                resolved = _resolve(folder, value)
                if not resolved.is_file():
                    problems.append(Problem(f"location.{key}", "the file does not exist", str(resolved)))
    products = raw.get("products")
    if isinstance(products, Mapping):
        for label, entry in products.items():
            if not isinstance(label, str) or not isinstance(entry, Mapping):
                continue
            features = entry.get("features")
            if isinstance(features, Mapping):
                value = features.get("file")
                if isinstance(value, str):
                    resolved = _resolve(folder, value)
                    if not resolved.is_file():
                        problems.append(
                            Problem(f"products.{label}.features.file", "the file does not exist", str(resolved))
                        )


def _store_list_problems(stores_part: Mapping[Any, Any], problems: list[Problem]) -> dict[str, Any]:
    """Return the string-named store entries and name each faulty name or class of the store list.

    A listed store with a faulty class stays in the map, so membership and machine-root checks
    still see it and do not report it as unlisted.
    """
    store_map: dict[str, Any] = {}
    for name, store_class in stores_part.items():
        if not isinstance(name, str):
            problems.append(Problem("stores_file.stores", "each store name must be a plain lower-case word", name))
            continue
        if not _NAME.match(name):
            problems.append(Problem("stores_file.stores", "each store name must be a plain lower-case word", name))
        if not isinstance(store_class, str) or store_class not in _STORE_CLASSES:
            problems.append(
                Problem(
                    f"stores_file.stores.{name}",
                    f"the store class must be one of {', '.join(_STORE_CLASSES)}",
                    store_class,
                )
            )
        store_map[name] = store_class
    return store_map


def _store_ref_problem(reference: Any, where: str, store_map: Mapping[str, Any], problems: list[Problem]) -> None:
    if isinstance(reference, Mapping):
        name = reference.get("store")
        if isinstance(name, str) and name not in store_map:
            problems.append(Problem(where, f"store {name!r} is not in the store list", name))


def _store_problems(raw: Mapping[str, Any], store_map: Mapping[str, Any], problems: list[Problem]) -> None:
    """Check the raw store and the stores named by the comparison sets against the store list."""
    raw_store = raw.get("raw_store")
    if isinstance(raw_store, str):
        if raw_store not in store_map:
            problems.append(Problem("raw_store", f"store {raw_store!r} is not in the store list", raw_store))
        elif store_map[raw_store] != _RAW_CLASS:
            problems.append(
                Problem(
                    "raw_store",
                    f"store {raw_store!r} has class {store_map[raw_store]!r}, not {_RAW_CLASS!r}",
                    raw_store,
                )
            )
    comparisons = raw.get("comparisons")
    if isinstance(comparisons, list):
        for index, item in enumerate(comparisons):
            if not isinstance(item, Mapping):
                continue
            for key in ("baseline", "yardstick"):
                _store_ref_problem(item.get(key), f"comparisons.{index}.{key}", store_map, problems)
            variants = item.get("variants")
            if isinstance(variants, list):
                for position, reference in enumerate(variants):
                    _store_ref_problem(reference, f"comparisons.{index}.variants.{position}", store_map, problems)


def _period_tables(raw: Mapping[str, Any], folder: Path, problems: list[Problem]) -> dict[str, NamedPeriodTable]:
    """Read each table of named periods a wanted result points to, once, keyed by its stated path."""
    tables: dict[str, NamedPeriodTable] = {}
    seen: set[str] = set()
    groups = raw.get("wanted_results")
    for index, group in enumerate(groups if isinstance(groups, list) else ()):
        periods = group.get("periods") if isinstance(group, Mapping) else None
        for item in periods if isinstance(periods, list) else (periods,):
            value = item.get("table") if isinstance(item, Mapping) else None
            if not isinstance(value, str) or not value or value in seen:
                continue
            seen.add(value)
            where = f"wanted_results.{index}.periods"
            path = _resolve(folder, value)
            if not path.is_file():
                problems.append(Problem(where, "the file does not exist", str(path)))
                continue
            parsed, table = _load_yaml(path, where, problems, key_prefix=(where,), name_file=True)
            if not parsed:
                continue
            try:
                tables[value] = NamedPeriodTable.model_validate(table)
            except ValidationError as exc:
                problems.extend(
                    Problem(f"{where}.{found.where}", f"{found.message} in {path}", found.value)
                    for found in _model_problems(exc)
                )
    return tables


def load_project(
    domain: str,
    project: str,
    *,
    estate: str | Path | None = None,
    machine: str | None = None,
    registry: Registry | None = None,
    preserved: Preserved | None = None,
) -> Project:
    """Read a project's fetch.yaml, store list and machine file, or refuse with every problem named.

    `preserved` asks for the preserved methods: paired steps are replaced while the file is checked.
    """
    problems: list[Problem] = []

    estate_value = estate if estate is not None else os.environ.get("HYDRO_FETCH_PROJECTS")
    estate_path: Path | None = None
    if not estate_value:
        problems.append(Problem("estate", "no estate is given and HYDRO_FETCH_PROJECTS is unset", estate_value))
    else:
        estate_path = Path(estate_value)
        if not estate_path.is_dir():
            problems.append(Problem("estate", "the estate does not exist", str(estate_path)))
            estate_path = None

    machine_value = machine if machine is not None else os.environ.get("HYDRO_FETCH_MACHINE")
    machine_name: str | None = None
    if not machine_value:
        problems.append(Problem("machine", "no machine is given and HYDRO_FETCH_MACHINE is unset", machine_value))
    elif not isinstance(machine_value, str) or not _NAME.match(machine_value):
        problems.append(Problem("machine", "must be a plain lower-case word", machine_value))
    else:
        machine_name = machine_value

    domain_ok = isinstance(domain, str) and bool(_NAME.match(domain))
    if not domain_ok:
        problems.append(Problem("domain", "must be a plain lower-case word", domain))
    project_ok = isinstance(project, str) and bool(_NAME.match(project))
    if not project_ok:
        problems.append(Problem("project", "must be a plain lower-case word", project))

    folder: Path | None = None
    if estate_path is not None and domain_ok and project_ok:
        folder = estate_path / domain / project

    machine_roots: Mapping[str, Any] | None = None
    if estate_path is not None and machine_name is not None:
        machine_path = estate_path / "machines" / f"{machine_name}.yaml"
        if not machine_path.is_file():
            problems.append(Problem("machine", f"unknown machine {machine_name!r}", machine_name))
        else:
            parsed, raw_machine = _load_yaml(
                machine_path,
                "machine",
                problems,
                key_prefix=("machine", machine_name),
                name_file=True,
            )
            if parsed:
                stores_part = raw_machine.get("stores") if isinstance(raw_machine, Mapping) else None
                if isinstance(stores_part, Mapping):
                    machine_roots = stores_part
                else:
                    problems.append(Problem("machine", "the file must hold a stores mapping", str(machine_path)))

    config: FetchConfig | None = None
    raw: Any = None
    raw_mapping: Mapping[str, Any] | None = None
    store_map: Mapping[str, Any] | None = None
    stores_path: Path | None = None
    period_tables: dict[str, NamedPeriodTable] = {}

    if folder is not None:
        fetch_path = folder / "fetch.yaml"
        if not fetch_path.is_file():
            problems.append(Problem("fetch.yaml", "the file does not exist", str(fetch_path)))
        else:
            parsed, raw = _load_yaml(fetch_path, "fetch.yaml", problems)
            if parsed:
                if isinstance(raw, Mapping):
                    raw_mapping = raw
                try:
                    context = preserved or (registry if registry is not None else load_registry())
                    config = FetchConfig.model_validate(raw, context=context)
                except ValidationError as exc:
                    problems.extend(_model_problems(exc))

    if folder is not None and raw_mapping is not None:
        stores_value = raw_mapping.get("stores_file")
        if isinstance(stores_value, str):
            stores_path = _resolve(folder, stores_value)
            if not stores_path.is_file():
                problems.append(Problem("stores_file", "the file does not exist", str(stores_path)))
            else:
                parsed, stores_raw = _load_yaml(
                    stores_path,
                    "stores_file",
                    problems,
                    key_prefix=("stores_file",),
                    name_file=True,
                )
                if parsed:
                    stores_part = stores_raw.get("stores") if isinstance(stores_raw, Mapping) else None
                    if isinstance(stores_part, Mapping):
                        store_map = _store_list_problems(stores_part, problems)
                    else:
                        problems.append(Problem("stores_file", "the file must hold a stores mapping", str(stores_path)))
        _file_problems(raw_mapping, folder, problems)
        period_tables = _period_tables(raw_mapping, folder, problems)
        if store_map is not None:
            _store_problems(raw_mapping, store_map, problems)

    stores: list[Store] = []
    if store_map is not None:
        for name, store_class in store_map.items():
            if machine_roots is not None:
                if name not in machine_roots:
                    problems.append(
                        Problem(
                            f"stores.{name}",
                            f"the machine file {machine_name!r} does not name store {name!r}",
                            name,
                        )
                    )
                    continue
                root = machine_roots[name]
                if not isinstance(root, str) or not root or not Path(root).is_absolute():
                    problems.append(Problem(f"stores.{name}", "the root must be an absolute path", root))
                    continue
                if isinstance(store_class, str) and store_class in _STORE_CLASSES:
                    stores.append(Store(name, store_class, Path(root)))

    if problems:
        raise ConfigurationError(problems)

    if folder is None or config is None or store_map is None and stores_path is not None:
        raise ConfigurationError([Problem("fetch.yaml", "the project could not be read", str(folder))])

    if preserved is not None:
        config = _with_preserved(config, preserved)

    location_path: Path | None = None
    if isinstance(config.location, PointsLocation):
        location_path = _resolve(folder, config.location.points)
    elif isinstance(config.location, PolygonLocation):
        location_path = _resolve(folder, config.location.polygon)
    features: dict[str, Path] = {}
    for label, entry in config.products.items():
        if entry.features is not None:
            features[label] = _resolve(folder, entry.features.file)
    paths = Paths(
        folder=folder,
        location=location_path,
        features=features,
        stores_file=_resolve(folder, config.stores_file) if config.stores_file is not None else None,
    )
    return Project(config=config, paths=paths, stores=tuple(stores), period_tables=period_tables, preserved=preserved)


def _with_preserved(config: FetchConfig, preserved: Preserved) -> FetchConfig:
    """Return the configuration with each replaced step in place of the one the file states."""
    products: dict[str, ProductEntry] = {}
    for label, entry in config.products.items():
        steps = []
        for index, step in enumerate(entry.steps):
            new = preserved.steps.get((label, index))
            if new is not None:
                step = step.model_copy(update={"option": new.option, "settings": dict(new.settings)})
            steps.append(step)
        products[label] = entry.model_copy(update={"steps": steps})
    return config.model_copy(update={"products": products})


def _reachable_datasets(config: FetchConfig, label: str) -> list[tuple[str, ProductEntry]]:
    """Return each dataset of one entry or its inputs with the entry that names it, in order."""
    datasets: list[tuple[str, ProductEntry]] = []
    seen_datasets: set[str] = set()
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited or name not in config.products:
            return
        visited.add(name)
        entry = config.products[name]
        for dataset in entry.datasets or ():
            if dataset not in seen_datasets:
                seen_datasets.add(dataset)
                datasets.append((dataset, entry))
        if entry.input is not None:
            visit(entry.input)
        for step in entry.steps:
            for target in step.inputs.values():
                visit(target)

    visit(label)
    return datasets


def lookups(project: Project | FetchConfig) -> tuple[Lookup, ...]:
    """Return one row for each dataset and station of all entries and their inputs.

    A dataset is paired with the stations of the entry that names it and of the outer entry where
    it states any, or with no station when neither does. The first and last day come from the
    project's time range, and each is None when the file leaves that day open.
    """
    config = project.config if isinstance(project, Project) else project
    first = config.time.first if config.time is not None else None
    last = config.time.last if config.time is not None else None
    rows: list[Lookup] = []
    seen: set[tuple[str, str | None]] = set()
    for label, entry in config.products.items():
        outer_stations = [station.id for station in entry.stations] if entry.stations else []
        for dataset, naming in _reachable_datasets(config, label):
            naming_stations = [station.id for station in naming.stations] if naming.stations else []
            stations: list[str | None] = []
            for station_id in (*naming_stations, *outer_stations):
                if station_id not in stations:
                    stations.append(station_id)
            if not stations:
                stations = [None]
            for station in stations:
                key = (dataset, station)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(Lookup(dataset, station, first, last))
    return tuple(rows)
