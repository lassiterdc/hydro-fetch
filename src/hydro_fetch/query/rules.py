"""The rules over several fields of the files a project is read from.

A rule is one function, registered with its name, the file it is about, the fields it is about and
its text. The reading of a file runs the registered functions of its scope and joins their
problems, and a rule has no other place. The scope is the model that is read, the reading of the
files of a project together, or one thing the walk through the steps of an entry meets.

A problem is a place, a message and the value found there.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import Any, NamedTuple

from pydantic import ValidationError

from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import GIVES_PRODUCT, SUPPORTED, KnownIssueWarning, OptionRefused, Registry
from hydro_fetch.query import entries, results
from hydro_fetch.query.extent import Extent

__all__ = ["RULES", "Reading", "Rule", "run", "validated"]

_Problem = tuple[tuple[Any, ...], str, Any]

_FETCH = "fetch.yaml"
_PERIODS = "periods"
_STORES = "stores.yaml"
_MACHINE = "machine.yaml"
_CLUSTER_MODES = ("batch_job", "1_job_many_srun_tasks")
_RAW_CLASS = "raw-retrieval"


class Rule(NamedTuple):
    """One rule over several fields."""

    name: str
    file: str
    fields: tuple[str, ...]
    text: str
    scope: str
    check: Callable[[Any], Iterable[_Problem]]


RULES: dict[str, Rule] = {}


def rule(scope: str, file: str, *fields: str, text: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a function as the rule of its name."""

    def register(check: Callable[[Any], Iterable[_Problem]]) -> Callable[[Any], Iterable[_Problem]]:
        RULES[check.__name__] = Rule(check.__name__, file, fields, text, scope, check)
        return check

    return register


@dataclass
class Reading:
    """What the rules of one reading look at: the file as stated, and what stands beside it."""

    raw: Mapping[str, Any]
    value: Any = None
    registry: Registry | None = None
    preserved: entries.Preserved | None = None
    stores: Mapping[str, Any] | None = None
    machine_stores: Mapping[str, Any] | None = None
    machine: str | None = None

    @cached_property
    def replaced(self) -> tuple[Mapping[str, Any], list[_Problem]]:
        """The product entries as the walk reads them, and the steps the preserved methods refuse.

        With preserved methods the paired steps are replaced, once.
        """
        products = self.raw.get("products")
        if self.registry is None or not isinstance(products, Mapping):
            return {}, []
        if self.preserved is None:
            return products, []
        problems: list[_Problem] = []
        replaced: dict[str, Any] = {}
        for label, entry in products.items():
            steps = entry.get("steps") if isinstance(entry, Mapping) else None
            if isinstance(label, str) and isinstance(steps, list):
                entry = {
                    **entry,
                    "steps": [_replaced_step(label, i, raw, self.preserved, problems) for i, raw in enumerate(steps)],
                }
            replaced[label] = entry
        return replaced, problems


def has_rules(scope: str) -> bool:
    """Whether a reading of this scope has anything to run."""
    return any(item.scope == scope for item in RULES.values())


def run(scope: str, reading: Any) -> list[_Problem]:
    """Return the problems of every rule of one scope."""
    return [found for item in list(RULES.values()) if item.scope == scope for found in item.check(reading)]


def problem(loc: tuple[Any, ...], message: str, value: Any) -> dict[str, Any]:
    """Return one problem as Pydantic takes it."""
    return {
        "type": "value_error",
        "loc": loc,
        "msg": f"Value error, {message}",
        "input": value,
        "ctx": {"error": ValueError(message)},
    }


def validated(scope: str, raw: Any, handler: Callable[[Any], Any], **context: Any) -> Any:
    """Read a model and run the rules of its scope, joining the form problems and theirs."""
    if not has_rules(scope):
        return handler(raw)
    errors: list[Any] = []
    value: Any = None
    try:
        value = handler(raw)
    except ValidationError as exc:
        errors.extend(exc.errors())
    if isinstance(raw, Mapping):
        reading = Reading(raw, value, **context)
        # The walk comes first: the rules about results read the steps it has replaced.
        found = _walk(reading) if scope == "FetchConfig" else []
        errors.extend(problem(*item) for item in [*found, *run(scope, reading)])
    if errors:
        raise ValidationError.from_exception_data(scope, errors)
    return value


def _walk(reading: Reading) -> list[_Problem]:
    """Return the problems of the rules about the steps of each entry."""
    products = reading.replaced[0]
    if not products or reading.registry is None:
        return []
    found = entries.follow_entries(products, registry=reading.registry, check=run)[1]
    return [(("products", *loc), message, value) for loc, message, value in found]


# The entries of a project file.


def _entry_mappings(raw: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    products = raw.get("products")
    if not isinstance(products, Mapping):
        return []
    return [
        (label, entry) for label, entry in products.items() if isinstance(label, str) and isinstance(entry, Mapping)
    ]


def _labels(raw: Mapping[str, Any]) -> set[str]:
    products = raw.get("products")
    return {label for label in products if isinstance(label, str)} if isinstance(products, Mapping) else set()


def _items(value: Any) -> list[tuple[int, Mapping[str, Any]]]:
    if not isinstance(value, list):
        return []
    return [(index, item) for index, item in enumerate(value) if isinstance(item, Mapping)]


def _try_date(value: Any) -> date | None:
    try:
        return entries.as_date(value)
    except ValueError:
        return None


def _order_problem(loc: tuple[Any, ...], period: Mapping[str, Any]) -> Iterator[_Problem]:
    first, last = _try_date(period.get("first")), _try_date(period.get("last"))
    if first is not None and last is not None and first > last:
        yield loc, f"first {first.isoformat()} is after last {last.isoformat()}", period


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.datasets",
    "products.*.input",
    text="An entry has exactly one of datasets and input.",
)
def one_source_for_an_entry(reading: Reading) -> Iterator[_Problem]:
    for label, entry in _entry_mappings(reading.raw):
        if (entry.get("datasets") is not None) == (entry.get("input") is not None):
            value = {"datasets": entry.get("datasets"), "input": entry.get("input")}
            yield ("products", label), "an entry has exactly one of datasets and input", value


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.datum",
    "products.*.input",
    text="An entry that starts from input states no datum.",
)
def input_entry_states_no_datum(reading: Reading) -> Iterator[_Problem]:
    for label, entry in _entry_mappings(reading.raw):
        stated = entry.get("datum")
        if entry.get("input") is None or stated is None:
            continue
        try:
            datum = entries.datum_text(stated)
        except ValueError:
            continue
        if datum is not None:
            yield ("products", label, "datum"), "an entry that starts from input states no datum", stated


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.stations",
    "location",
    "extent",
    text="An entry without stations needs a location, unless extent is `full_domain`.",
)
def entry_without_stations_needs_a_location(reading: Reading) -> Iterator[_Problem]:
    if reading.raw.get("location") is not None or reading.raw.get("extent") == Extent.full_domain:
        return
    for label, entry in _entry_mappings(reading.raw):
        if not entry.get("stations"):
            message = "an entry without stations needs a location, unless extent is full_domain"
            yield ("products", label), message, entry.get("stations")


@rule(
    "FetchConfig",
    _FETCH,
    "raw_store",
    "products.*.datasets",
    text="`raw_store` is stated, as a name or `null`, when an entry names a dataset.",
)
def raw_store_is_stated_for_datasets(reading: Reading) -> Iterator[_Problem]:
    raw = reading.raw
    if "raw_store" not in raw and any(entry.get("datasets") is not None for _, entry in _entry_mappings(raw)):
        message = "raw_store is stated when an entry names a dataset; write null to read from stores alone"
        yield ("raw_store",), message, None


@rule("FetchConfig", _FETCH, "time.first", "time.last", text="The first day of the request is not after its last.")
def time_in_order(reading: Reading) -> Iterator[_Problem]:
    declared = reading.raw.get("time")
    if isinstance(declared, Mapping):
        yield from _order_problem(("time",), declared)


@rule(
    "FetchConfig",
    _FETCH,
    "excluded_periods.first",
    "excluded_periods.last",
    text="The first day left out is not after the last.",
)
def excluded_period_in_order(reading: Reading) -> Iterator[_Problem]:
    for index, item in _items(reading.raw.get("excluded_periods")):
        yield from _order_problem(("excluded_periods", index), item)


@rule(
    "FetchConfig",
    _FETCH,
    "excluded_periods.dataset",
    "excluded_periods.product",
    text="An excluded period has exactly one of dataset and product.",
)
def excluded_period_names_one_thing(reading: Reading) -> Iterator[_Problem]:
    for index, item in _items(reading.raw.get("excluded_periods")):
        if (item.get("dataset") is not None) == (item.get("product") is not None):
            value = {"dataset": item.get("dataset"), "product": item.get("product")}
            yield ("excluded_periods", index), "an excluded period has exactly one of dataset and product", value


@rule(
    "FetchConfig",
    _FETCH,
    "excluded_periods.product",
    "products",
    text="The product of an excluded period is a label of an entry of the file.",
)
def excluded_period_names_a_product(reading: Reading) -> Iterator[_Problem]:
    labels = _labels(reading.raw)
    for index, item in _items(reading.raw.get("excluded_periods")):
        product = item.get("product")
        if isinstance(product, str) and product not in labels:
            yield ("excluded_periods", index, "product"), f"unknown product label {product!r}", product


@rule(
    "FetchConfig",
    _FETCH,
    "wanted_results.products",
    "wanted_results.alignment.to",
    "products",
    text="Each role of a wanted result, and the entry it is aligned to, is a label of an entry of the file.",
)
def wanted_result_names_a_product(reading: Reading) -> Iterator[_Problem]:
    labels = _labels(reading.raw)
    for index, group in _items(reading.raw.get("wanted_results")):
        named: list[tuple[tuple[Any, ...], str, Any]] = []
        roles = group.get("products")
        if isinstance(roles, Mapping):
            for role, value in roles.items():
                if isinstance(value, list):
                    named += [(("products", role, i), f"role {role!r}", name) for i, name in enumerate(value)]
                else:
                    named.append((("products", role), f"role {role!r}", value))
        alignment = group.get("alignment")
        if isinstance(alignment, Mapping):
            named.append((("alignment", "to"), "alignment", alignment.get("to")))
        for suffix, what, name in named:
            if isinstance(name, str) and name not in labels:
                message = f"group {index}, {what}: {name!r} is no product entry of this file"
                yield ("wanted_results", index, *suffix), message, name


@rule(
    "FetchConfig",
    _FETCH,
    "deliveries.product",
    "products",
    text="The product of a delivery is a label of an entry of the file.",
)
def delivery_names_a_product(reading: Reading) -> Iterator[_Problem]:
    labels = _labels(reading.raw)
    for index, item in _items(reading.raw.get("deliveries")):
        product = item.get("product")
        if isinstance(product, str) and product not in labels:
            yield ("deliveries", index, "product"), f"unknown product label {product!r}", product


@rule("FetchConfig", _FETCH, "comparisons.name", text="No two comparisons have the same name.")
def comparison_names_differ(reading: Reading) -> Iterator[_Problem]:
    names: set[str] = set()
    for index, item in _items(reading.raw.get("comparisons")):
        name = item.get("name")
        if isinstance(name, str):
            if name in names:
                yield ("comparisons", index, "name"), f"comparison name {name!r} stands twice", name
            names.add(name)


@rule(
    "FetchConfig",
    _FETCH,
    "comparisons.periods",
    text="The first day of a period of a comparison is not after its last.",
)
def comparison_period_in_order(reading: Reading) -> Iterator[_Problem]:
    for index, item in _items(reading.raw.get("comparisons")):
        periods = item.get("periods")
        if isinstance(periods, Mapping):
            yield from _order_problem(("comparisons", index, "periods"), periods)
        for position, period in _items(periods):
            yield from _order_problem(("comparisons", index, "periods", position), period)


def _compared(raw: Mapping[str, Any]) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """Yield the place and the value of each product a comparison names."""
    for index, item in _items(raw.get("comparisons")):
        for key in ("baseline", "yardstick"):
            yield ("comparisons", index, key), item.get(key)
        variants = item.get("variants")
        if isinstance(variants, list):
            for position, value in enumerate(variants):
                yield ("comparisons", index, "variants", position), value


@rule(
    "FetchConfig",
    _FETCH,
    "comparisons.baseline",
    "comparisons.variants",
    "comparisons.yardstick",
    "products",
    text="A product a comparison names by a label is an entry of the file.",
)
def comparison_names_a_product(reading: Reading) -> Iterator[_Problem]:
    labels = _labels(reading.raw)
    for loc, value in _compared(reading.raw):
        if isinstance(value, str) and value not in labels:
            yield loc, f"unknown product label {value!r}", value


@rule(
    "FetchConfig",
    _FETCH,
    "stores_file",
    "raw_store",
    "comparisons.baseline",
    "comparisons.variants",
    "comparisons.yardstick",
    text="`stores_file` is stated when `raw_store` or a comparison names a store.",
)
def stores_file_is_stated_for_stores(reading: Reading) -> Iterator[_Problem]:
    raw = reading.raw
    if raw.get("stores_file") is not None:
        return
    if raw.get("raw_store") is not None or any(
        isinstance(value, Mapping) and "store" in value for _, value in _compared(raw)
    ):
        yield ("stores_file",), "stores_file is stated when raw_store or a comparison names a store", None


def _raw_edges(products: Mapping[str, Any]) -> dict[str, list[tuple[tuple[Any, ...], str]]]:
    """Return each label and where its inputs come from: the entry input and each step input."""
    edges: dict[str, list[tuple[tuple[Any, ...], str]]] = {}
    for label, entry in products.items():
        if not isinstance(label, str) or not isinstance(entry, Mapping):
            continue
        targets: list[tuple[tuple[Any, ...], str]] = []
        source = entry.get("input")
        if isinstance(source, str):
            targets.append((("input",), source))
        for index, step in _items(entry.get("steps")):
            inputs = step.get("inputs")
            if isinstance(inputs, Mapping):
                for role, target in inputs.items():
                    if isinstance(target, str):
                        targets.append((("steps", index, "inputs", role), target))
        edges[label] = targets
    return edges


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.input",
    "products.*.steps.inputs",
    "products",
    text="The input of an entry or of a step is a label of an entry of the file.",
)
def input_names_an_entry(reading: Reading) -> Iterator[_Problem]:
    products = reading.raw.get("products")
    if not isinstance(products, Mapping):
        return
    labels = _labels(reading.raw)
    for label, targets in _raw_edges(products).items():
        for where, target in targets:
            if target not in labels:
                yield ("products", label, *where), f"unknown input label {target!r}", target


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.input",
    "products.*.steps.inputs",
    text="No entry reaches itself through its inputs.",
)
def inputs_make_no_circle(reading: Reading) -> Iterator[_Problem]:
    products = reading.raw.get("products")
    if not isinstance(products, Mapping):
        return
    edges = _raw_edges(products)
    state: dict[str, int] = {}
    path: list[str] = []
    problems: list[_Problem] = []

    def visit(label: str) -> None:
        state[label] = 1
        path.append(label)
        for where, target in edges[label]:
            if target not in edges:
                continue
            if state.get(target) == 1:
                cycle = path[path.index(target) :] + [target]
                message = f"an entry reaches itself through its inputs: {' -> '.join(cycle)}"
                problems.append((("products", label, *where), message, target))
            elif target not in state:
                visit(target)
        path.pop()
        state[label] = 2

    for label in edges:
        if label not in state:
            visit(label)
    yield from problems


def _names(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, str) and item for item in value)


@rule(
    "ProductEntry",
    _FETCH,
    "products.*.datasets",
    "products.*.quantity",
    text="The datasets of an entry are known and supply its quantity, alone or together.",
)
def datasets_supply_the_quantity(reading: Reading) -> Iterator[_Problem]:
    registry = reading.registry
    quantity, datasets = reading.raw.get("quantity"), reading.raw.get("datasets")
    if registry is None or not _names(datasets):
        return
    try:
        if isinstance(quantity, str) and quantity:
            entries.resolve_datasets(quantity, datasets, registry=registry)
        else:
            for name in datasets:
                entries.check_dataset(name, registry=registry)
    except ValueError as exc:
        yield ("datasets",), str(exc), datasets


@rule(
    "ProductEntry",
    _FETCH,
    "products.*.datum",
    "products.*.datasets",
    "products.*.quantity",
    text="A level has a vertical datum, and no other quantity has one.",
)
def datum_only_for_a_level(reading: Reading) -> Iterator[_Problem]:
    registry = reading.registry
    quantity, datasets, stated = (reading.raw.get(key) for key in ("quantity", "datasets", "datum"))
    if registry is None or not isinstance(quantity, str) or not quantity or not _names(datasets):
        return
    try:
        entries.resolve_datasets(quantity, datasets, registry=registry)
        datum = entries.datum_text(stated)
    except ValueError:
        return
    if datum is not None and not re.match(entries.DATUM_PATTERN, datum):
        return
    try:
        entries.check_datum(quantity, datasets, datum, registry=registry)
    except ValueError as exc:
        yield ("datum",), str(exc), stated


@rule(
    "Step",
    _FETCH,
    "products.*.steps.decision",
    "products.*.steps.option",
    "products.*.steps.settings",
    text="The registry has the option under the decision and accepts its settings.",
)
def step_choice_fits_the_registry(reading: Reading) -> Iterator[_Problem]:
    # With preserved methods the choices are checked after the paired steps are replaced.
    if reading.registry is None or reading.preserved is not None:
        return
    raw = reading.raw
    decision, option, settings = raw.get("decision"), raw.get("option"), raw.get("settings", {})
    if isinstance(decision, str) and isinstance(option, str | None) and isinstance(settings, Mapping):
        try:
            entries.resolve_step(decision, option, settings, registry=reading.registry)
        except ValueError as exc:
            yield (), str(exc), raw


def _replaced_step(
    label: str,
    index: int,
    raw: Any,
    preserved: entries.Preserved,
    problems: list[_Problem],
) -> Mapping[str, Any] | None:
    """Return one step as the preserved methods have it, or None for one that is refused.

    The defaults of the current option are filled in first, so a shared setting the file leaves out
    keeps them. The settings of the step that comes back are checked by the registry; a step that is
    not replaced is checked as it stands.
    """
    from hydro_fetch.equivalence import method_pairs

    if not isinstance(raw, Mapping):
        return None
    registry = preserved.registry
    decision, option, settings = raw.get("decision"), raw.get("option"), raw.get("settings", {})
    if not (isinstance(decision, str) and isinstance(option, str | None) and isinstance(settings, Mapping)):
        return None  # the form check already names it
    where = ("products", label, "steps", index)
    found = registry.decisions.get(decision)
    name = found.default if option is None and found is not None else option
    current = None if found is None or name is None else found.options.get(name)
    if current is None or current.state != SUPPORTED:
        try:
            entries.resolve_step(decision, option, settings, registry=registry)
        except ValueError as exc:
            problems.append((where, f"entry {label!r}: {exc}", raw))
        return None

    named = f"entry {label!r}, {decision}={name}"
    found_before = len(problems)
    stated: dict[str, Any] = {}
    for key, value in settings.items():
        if key not in current.settings:
            problems.append(((*where, "settings", key), f"{named}: unknown setting {key!r}", value))
        elif current.settings[key].supplied:
            message = f"{named}: the request fills in {key!r}; the file must not"
            problems.append(((*where, "settings", key), message, value))
        else:
            stated[key] = value
    defaults = {
        key: setting.default
        for key, setting in current.settings.items()
        if key not in stated and not setting.contested and not setting.supplied
    }
    try:
        swapped = method_pairs.swap_preserved(
            [MethodStep(decision, name, {**defaults, **stated})],
            pre_refactor_method=True,
            preserved_settings=preserved.settings,
            registry=registry,
            pairs=preserved.listed,
            ledger=preserved.ledger,
        )
    except OptionRefused as exc:
        legacy = next(pair.legacy for pair in preserved.listed if pair.current == current.implementation)
        target = next((key for key, item in found.options.items() if item.implementation == legacy), legacy)
        problems.append((where, f"{named}, replaced by the preserved {decision}={target}: {exc}", raw))
        return None
    if not swapped.pairs:
        try:
            entries.resolve_step(decision, option, stated, registry=registry)
        except ValueError as exc:
            problems.append((where, f"{named}: {exc}", raw))
    if len(problems) > found_before:
        return None
    if not swapped.pairs:
        return raw
    step = swapped.steps[0]
    preserved.steps[label, index] = step
    preserved.pairs.setdefault(label, set()).update(swapped.pairs)
    return {**raw, "option": step.option, "settings": dict(step.settings)}


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.steps.decision",
    "products.*.steps.option",
    "products.*.steps.settings",
    text="With the preserved methods, each step that replaces a paired one is accepted.",
)
def preserved_step_is_accepted(reading: Reading) -> Iterator[_Problem]:
    yield from reading.replaced[1]


@rule(
    "followed.dataset",
    _FETCH,
    "products.*.stations",
    "products.*.datasets",
    text="A dataset without a grid needs a station.",
)
def dataset_without_a_grid_needs_a_station(use: entries.DatasetUse) -> Iterator[_Problem]:
    if use.dataset.grid is None and not use.entry.get("stations"):
        message = f"entry {use.label!r}: dataset {use.name!r} has no grid, so the entry needs a station"
        yield (use.label,), message, use.entry.get("stations")


def _reached(products: Mapping[str, Mapping[str, Any]], top: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Yield ``top`` and every entry it reads, through its input or the inputs of its steps."""
    labels = [top]
    for label in labels:  # grows while it is walked
        entry = products[label]
        yield label, entry
        targets = [entry.get("input")]
        for _, step in _items(entry.get("steps")):
            if isinstance(step.get("inputs"), Mapping):
                targets += step["inputs"].values()
        labels += [
            target for target in targets if isinstance(target, str) and target in products and target not in labels
        ]


@rule(
    "FetchConfig",
    _FETCH,
    "products.*.datum",
    "products.*.stations",
    "products.*.datasets",
    text="The entries that ask one station of a dataset state one vertical datum.",
)
def one_datum_for_a_station(reading: Reading) -> Iterator[_Problem]:
    # A look-up is of one dataset and station, so its one listing can hold the files of one datum.
    products = dict(_entry_mappings(reading.raw))
    asked: dict[tuple[str, str], tuple[str, str]] = {}
    refused: set[tuple[str, str]] = set()
    for top, outer in products.items():
        for label, entry in _reached(products, top):
            datasets = entry.get("datasets")
            try:
                datum = entries.datum_text(entry.get("datum"))
            except ValueError:
                continue
            if datum is None or not _names(datasets):
                continue
            stations = [
                str(item["id"]) for part in (entry, outer) for _, item in _items(part.get("stations")) if "id" in item
            ]
            for key in [(dataset, station) for dataset in datasets for station in stations]:
                first, named = asked.setdefault(key, (datum, label))
                if datum != first and key not in refused:
                    refused.add(key)
                    message = (
                        f"station {key[1]} of dataset {key[0]!r} is asked with the datum {first!r} by entry "
                        f"{named!r} and {datum!r} by entry {label!r}; one station takes one datum"
                    )
                    yield ("products", label, "datum"), message, datum


@rule(
    "followed.step",
    _FETCH,
    "products.*.steps.option",
    "products.*.steps.decision",
    text="The option of a step gives a product, not a result.",
)
def step_gives_a_product(use: entries.StepUse) -> Iterator[_Problem]:
    if use.option.gives != GIVES_PRODUCT:
        yield use.where, f"{use.named}: the option gives a result, not a product", use.stated


@rule(
    "followed.step",
    _FETCH,
    "products.*.features",
    "products.*.steps.option",
    text="A step that works on features needs the feature file of its entry.",
)
def step_has_its_feature_file(use: entries.StepUse) -> Iterator[_Problem]:
    if use.option.features is not None and not use.has_features:
        yield use.where, f"{use.named}: the step needs a feature file", use.stated


@rule(
    "followed.entry",
    _FETCH,
    "products.*.features",
    "products.*.steps.option",
    text="A feature file is used by a step of its entry.",
)
def feature_file_is_used(use: entries.EntryUse) -> Iterator[_Problem]:
    if use.entry.get("features") is not None and all(option.features is None for option in use.options):
        yield (use.label, "features"), f"entry {use.label!r}: no step uses the feature file", use.entry.get("features")


@rule(
    "followed.step",
    _FETCH,
    "products.*.steps.settings",
    "products.*.steps.option",
    text="The file states no setting that the request fills in.",
)
def file_leaves_supplied_settings_out(use: entries.StepUse) -> Iterator[_Problem]:
    if use.option.gives != GIVES_PRODUCT:
        return
    for name, value in use.stated.get("settings", {}).items():
        if use.option.settings[name].supplied:
            message = f"{use.named}: the request fills in {name!r}; the file must not"
            yield (*use.where, "settings", name), message, value


@rule(
    "followed.step",
    _FETCH,
    "products.*.steps.inputs",
    "products.*.steps.option",
    text="Each input of a step is under a role the option lists.",
)
def step_inputs_name_roles_of_the_option(use: entries.StepUse) -> Iterator[_Problem]:
    if use.option.gives != GIVES_PRODUCT:
        return
    for role in use.unlisted:
        message = f"{use.named}: the option lists no role {role!r}; its roles are {sorted(use.option.margins)}"
        yield (*use.where, "inputs", role), message, use.inputs[role]


@rule(
    "followed.step",
    _FETCH,
    "products.*.steps.inputs",
    "products.*.steps.option",
    text="The inputs of a step leave exactly one role of the option for the main input.",
)
def step_leaves_one_role_for_the_main_input(use: entries.StepUse) -> Iterator[_Problem]:
    if use.option.gives != GIVES_PRODUCT:
        return
    if len(use.main_roles) != 1:
        message = f"{use.named}: the step must leave exactly one role for the main input and leaves {use.main_roles}"
        yield use.where, message, dict(use.inputs)


@rule(
    "followed.kind",
    _FETCH,
    "products.*.steps.option",
    "products.*.steps.inputs",
    "products.*.datasets",
    "products.*.quantity",
    text="The kinds of the inputs of a step are kinds its option takes.",
)
def step_kinds_fit_the_option(refused: entries.KindRefusal) -> Iterator[_Problem]:
    yield refused.use.where, f"{refused.use.named}: {refused.reason}", refused.use.stated


@rule(
    "FetchConfig",
    _FETCH,
    "wanted_results.options.option",
    "wanted_results.alignment.method",
    "wanted_results.alignment.reducer",
    "comparisons.measures.measure",
    "comparisons.matching.method",
    "comparisons.matching.reducer",
    text="A name that stands under several decisions is written decision=option.",
)
def shared_name_is_qualified(reading: Reading) -> Iterator[_Problem]:
    if reading.registry is not None:
        yield from entries.name_problems(reading.raw, registry=reading.registry)


def _accepted(entry: Mapping[str, Any], registry: Registry) -> bool:
    """Whether the form and the registry checks of an entry alone accept it."""
    from hydro_fetch.query.config import ProductEntry

    try:
        with warnings.catch_warnings():
            # The check of the file has shown them.
            warnings.simplefilter("ignore", KnownIssueWarning)
            ProductEntry.model_validate(entry, context=registry)
    except ValidationError:
        return False
    return True


def _checked_entries(reading: Reading) -> dict[str, Any]:
    """Return the entries a result can be checked against, with preserved steps in place."""
    found = dict(_entry_mappings(reading.raw))
    if reading.preserved is not None:
        for (label, index), step in reading.preserved.steps.items():
            entry = found.get(label)
            if entry is not None:
                steps = list(entry["steps"])
                steps[index] = {**steps[index], "option": step.option, "settings": dict(step.settings)}
                found[label] = {**entry, "steps": steps}
    assert reading.registry is not None
    return {label: entry for label, entry in found.items() if _accepted(entry, reading.registry)}


@rule(
    "FetchConfig",
    _FETCH,
    "wanted_results.options",
    "wanted_results.products",
    "wanted_results.periods",
    "wanted_results.alignment",
    "products",
    text="The products, periods and alignment of a wanted result fit what its option asks for.",
)
def wanted_result_fits_its_products(reading: Reading) -> Iterator[_Problem]:
    """A result of a faulty group or entry, or with a shared name, is passed over: it is named already."""
    from hydro_fetch.query.config import ResultGroup

    registry, groups = reading.registry, reading.raw.get("wanted_results")
    if registry is None or not isinstance(groups, list):
        return
    # The places of the shared names: an option of a group, or the alignment of a group.
    shared = [loc for loc, _, _ in entries.name_problems(reading.raw, registry=registry) if loc[0] == "wanted_results"]
    shared_options = {(loc[1], loc[3]) for loc in shared if loc[2] == "options"}
    shared_groups = {loc[1] for loc in shared if loc[2] == "alignment"}
    products = _checked_entries(reading)
    for index, group in enumerate(groups):
        options = group.get("options") if isinstance(group, Mapping) else None
        if index in shared_groups or not isinstance(options, list):
            continue
        for position, item in enumerate(options):
            if (index, position) in shared_options:
                continue
            try:
                # One option at a time, so a faulty one does not hide the others.
                [wanted] = ResultGroup.model_validate({**group, "options": [item]}).wanted()
            except ValidationError:
                continue
            answer = results.check_wanted(wanted, products, registry=registry)
            for found in answer.problems if answer is not None else ():
                message = f"group {index}, option {wanted.option!r}: {found.where}: {found.message}"
                yield ("wanted_results", index, "options", position), message, found.value


@rule(
    "Limits",
    _FETCH,
    "wanted_results.options.limits.lower",
    "wanted_results.options.limits.upper",
    text="A limit has a lower bound, an upper bound or both.",
)
def limit_has_a_bound(reading: Reading) -> Iterator[_Problem]:
    if reading.raw.get("lower") is None and reading.raw.get("upper") is None:
        yield (), "a limit has a lower bound, an upper bound or both", reading.raw


@rule(
    "Limits",
    _FETCH,
    "wanted_results.options.limits.lower",
    "wanted_results.options.limits.upper",
    text="The lower bound of a limit does not lie above its upper bound.",
)
def limit_bounds_in_order(reading: Reading) -> Iterator[_Problem]:
    lower, upper = reading.raw.get("lower"), reading.raw.get("upper")
    if isinstance(lower, int | float) and isinstance(upper, int | float) and lower > upper:
        yield (), f"lower bound {lower} lies above upper bound {upper}", reading.raw


@rule("NamedPeriod", _PERIODS, "periods.start", "periods.end", text="A named period does not end before it starts.")
def period_ends_after_it_starts(reading: Reading) -> Iterator[_Problem]:
    period = reading.value
    if period is not None and period.end < period.start:
        yield (), f"period {period.name!r} ends before it starts", reading.raw


@rule("NamedPeriodTable", _PERIODS, "periods.name", text="No two named periods of a table have the same name.")
def period_names_differ(reading: Reading) -> Iterator[_Problem]:
    rows = reading.raw.get("periods")
    if isinstance(rows, list):
        names = [row["name"] for row in rows if isinstance(row, Mapping) and isinstance(row.get("name"), str)]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            yield ("periods",), f"period names stand twice: {', '.join(map(repr, twice))}", twice


# The files of a project together.


@rule(
    "project",
    _FETCH,
    "raw_store",
    "stores_file",
    text="The raw store is in the store list, with the class raw-retrieval.",
)
def raw_store_is_a_listed_raw_store(reading: Reading) -> Iterator[_Problem]:
    stores, name = reading.stores, reading.raw.get("raw_store")
    if stores is None or not isinstance(name, str):
        return
    if name not in stores:
        yield ("raw_store",), f"store {name!r} is not in the store list", name
    elif stores[name] != _RAW_CLASS:
        yield ("raw_store",), f"store {name!r} has class {stores[name]!r}, not {_RAW_CLASS!r}", name


@rule(
    "project",
    _FETCH,
    "comparisons.baseline",
    "comparisons.variants",
    "comparisons.yardstick",
    "stores_file",
    text="A store a comparison names is in the store list.",
)
def compared_store_is_listed(reading: Reading) -> Iterator[_Problem]:
    if reading.stores is None:
        return
    for loc, value in _compared(reading.raw):
        name = value.get("store") if isinstance(value, Mapping) else None
        if isinstance(name, str) and name not in reading.stores:
            yield loc, f"store {name!r} is not in the store list", name


@rule("project", _STORES, "stores", text="The machine file gives a root to each store of the store list.")
def listed_store_has_a_root(reading: Reading) -> Iterator[_Problem]:
    if reading.stores is None or reading.machine_stores is None:
        return
    for name in reading.stores:
        if name not in reading.machine_stores:
            yield ("stores", name), f"the machine file {reading.machine!r} does not name store {name!r}", name


# The machine file.


@rule(
    "Modes",
    _MACHINE,
    "run.modes.local",
    "run.modes.batch_job",
    "run.modes.1_job_many_srun_tasks",
    text="A machine names at least one mode.",
)
def machine_names_a_mode(reading: Reading) -> Iterator[_Problem]:
    modes = reading.value
    if modes is not None and modes.local is None and modes.batch_job is None and modes.large_job is None:
        yield (), "must name at least one mode", reading.raw


@rule(
    "machine",
    _MACHINE,
    "run.modes",
    "run.image",
    "run.step",
    "slurm",
    text="A machine with a cluster mode states slurm, the image and the job of a step.",
)
def cluster_mode_has_its_settings(reading: Reading) -> Iterator[_Problem]:
    run_part = reading.raw.get("run")
    modes = run_part.get("modes") if isinstance(run_part, Mapping) else None
    if not isinstance(modes, Mapping) or all(modes.get(name) is None for name in _CLUSTER_MODES):
        return
    for loc, part in ((("run", "image"), run_part), (("run", "step"), run_part), (("slurm",), reading.raw)):
        if loc[-1] not in part:
            yield loc, "a cluster mode needs it", None


@rule(
    "machine",
    _MACHINE,
    "run.requests_per_source",
    text="A limit on requests states `default`, which holds for every source without its own.",
)
def requests_state_a_default(reading: Reading) -> Iterator[_Problem]:
    run_part = reading.raw.get("run")
    requests = run_part.get("requests_per_source") if isinstance(run_part, Mapping) else None
    if isinstance(requests, Mapping) and "default" not in requests:
        yield ("run", "requests_per_source", "default"), "must be stated", None
