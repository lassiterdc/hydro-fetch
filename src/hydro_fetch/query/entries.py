"""Registry checks the rules call, the walk through the steps of each entry, and the expansion of one entry.

The model hands each choice to the registry of `product` instead of repeating a registry rule.
An entry expands to the datasets it reads, in order without repeats, and to its steps, where the
steps of an input come before the step that uses it and an entry reached twice contributes its
steps once. The keys of the identity are not worked out here.

`follow_entries` follows kind, datum and grid through the steps of each entry and hands what it
meets to the rules of `query.rules`, and `find_option` looks an option up by its name alone.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from typing import Any, NamedTuple

from hydro_fetch.failures import ProcessingError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import (
    GIVES_PRODUCT,
    GIVES_RESULT,
    SUPPORTED,
    Dataset,
    Kind,
    KnownIssueWarning,
    Option,
    OptionRefused,
    Registry,
    follow_kind,
    resolve,
    resolve_source,
)

__all__ = [
    "DATUM_PATTERN",
    "DatasetUse",
    "EntryUse",
    "Expansion",
    "Followed",
    "KindRefusal",
    "Preserved",
    "StepUse",
    "as_date",
    "check_dataset",
    "check_datum",
    "datum_text",
    "expand",
    "find_option",
    "follow_entries",
    "name_problems",
    "resolve_datasets",
    "resolve_step",
]

_NO_DATUM = {"", "none", "null", "unknown"}
_NO_DATUM_WORDS = r"(?:[Nn][Oo][Nn][Ee]|[Nn][Uu][Ll][Ll]|[Uu][Nn][Kk][Nn][Oo][Ww][Nn])"
DATUM_PATTERN = rf"^(?:[0-9A-Z]+|\s*{_NO_DATUM_WORDS}\s*|\s*)$"
_DATE_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_Problem = tuple[tuple[Any, ...], str, Any]
_Check = Callable[[str, Any], Iterable[_Problem]]


class Expansion(NamedTuple):
    """The datasets an entry reads, in order without repeats, and its steps in order."""

    datasets: tuple[str, ...]
    steps: tuple[MethodStep, ...]


class Followed(NamedTuple):
    """What an entry gives: its kind, the name of its datum or None, and its grid.

    `grid` is a grid, `none` for a product on no grid, or `unknown` when no option or agreeing
    input tells it.
    """

    kind: Kind
    datum: str | None
    grid: Grid | str


class DatasetUse(NamedTuple):
    """One dataset an entry reads."""

    label: str
    entry: Mapping[str, Any]
    name: str
    dataset: Dataset


class StepUse(NamedTuple):
    """One step of an entry, as stated and with its option."""

    label: str
    index: int
    stated: Mapping[str, Any]
    step: MethodStep
    option: Option
    has_features: bool

    @property
    def where(self) -> tuple[Any, ...]:
        """The place of the step, as a path of keys and indexes."""
        return (self.label, "steps", self.index)

    @property
    def named(self) -> str:
        """The entry and the step's option, as a message names them."""
        return f"entry {self.label!r}, {self.step.decision}={self.step.option}"

    @property
    def inputs(self) -> Mapping[str, str]:
        """The dataset or entry the step states for each role of an input."""
        return self.stated.get("inputs", {})

    @property
    def unlisted(self) -> list[str]:
        """The roles of the inputs that the option does not list."""
        return sorted(set(self.inputs) - set(self.option.margins))

    @property
    def main_roles(self) -> list[str]:
        """The roles of the option that no further input takes."""
        return sorted(set(self.option.margins) - set(self.inputs))


class KindRefusal(NamedTuple):
    """A step whose option refuses the kinds of its inputs, with the reason."""

    use: StepUse
    reason: str


class EntryUse(NamedTuple):
    """One entry with the options of its steps."""

    label: str
    entry: Mapping[str, Any]
    options: tuple[Option, ...]


def as_date(value: Any) -> date:
    """Return the date a value states, as `date` or as text in the form YYYY-MM-DD."""
    if isinstance(value, datetime):
        raise ValueError("must be a date, not a datetime")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _DATE_TEXT.match(value):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"is not a date: {value}") from exc
    raise ValueError("must be a date in the form YYYY-MM-DD")


def datum_text(value: Any) -> str | None:
    """Return a stated datum, or None for a blank, null or the words none, null and unknown."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("must be a name of a vertical datum")
    if value.strip().lower() in _NO_DATUM:
        return None
    return value


def resolve_step(
    decision: str,
    option: str | None,
    settings: Mapping[str, Any],
    *,
    registry: Registry | None,
) -> MethodStep:
    """Return the step the registry allows for a decision, or raise OptionRefused."""
    return resolve(decision, option, dict(settings), registry=registry)


def resolve_datasets(quantity: str, datasets: list[str], *, registry: Registry) -> tuple[str, ...]:
    """Return the datasets that supply a quantity, or raise OptionRefused."""
    return resolve_source(quantity, datasets, registry=registry)


def check_dataset(name: str, *, registry: Registry) -> None:
    """Refuse a dataset name the registry does not know."""
    if name not in registry.datasets:
        raise ValueError(f"unknown dataset {name!r}")


def check_datum(quantity: str, datasets: list[str], datum: str | None, *, registry: Registry) -> None:
    """Refuse a missing datum for a level, and a datum for a quantity that is not a level."""
    kinds: list[str | None] = []
    for name in datasets:
        dataset = registry.datasets.get(name)
        if dataset is None:
            return  # the datasets check already names it
        facts = dataset.quantities.get(quantity)
        if facts is None:
            return  # the datasets check already names it
        kinds.append(facts.kind)
    level = "level" in kinds
    if level and datum is None:
        raise ValueError(
            f"datum is required: quantity {quantity!r} is a level in {', '.join(repr(name) for name in datasets)}"
        )
    if not level and datum is not None:
        raise ValueError(
            f"datum is refused: quantity {quantity!r} is not a level in {', '.join(repr(name) for name in datasets)}"
        )


def expand(
    products: Mapping[str, Any],
    label: str,
    *,
    registry: Registry | None = None,
) -> Expansion:
    """Return the datasets and the ordered steps of one product entry.

    The datasets come in the order first seen, without repeats. The steps of an input come before
    the step that uses it, and an entry reached twice contributes its steps once.
    """
    datasets: list[str] = []
    seen_datasets: set[str] = set()
    steps: list[MethodStep] = []
    visited: set[str] = set()
    active: set[str] = set()

    def add_datasets(names: Any) -> None:
        for name in names or ():
            if name not in seen_datasets:
                seen_datasets.add(name)
                datasets.append(name)

    def visit(name: str) -> None:
        if name in visited:
            return
        if name in active:
            raise ValueError(f"an entry reaches itself through its inputs: {name}")
        if name not in products:
            raise KeyError(f"unknown product label {name!r}")
        entry = products[name]
        active.add(name)
        add_datasets(entry.datasets)
        source = entry.input
        if source is not None:
            visit(source)
        for step in entry.steps:
            inputs = dict(step.inputs)
            for role in inputs:
                visit(inputs[role])
            resolved = resolve_step(
                step.decision,
                step.option,
                step.settings,
                registry=registry,
            )
            steps.append(
                MethodStep(
                    decision=resolved.decision,
                    option=resolved.option,
                    settings=resolved.settings,
                    inputs={role: (target,) for role, target in inputs.items()},
                    produces=(name,),
                )
            )
        active.discard(name)
        visited.add(name)

    visit(label)
    return Expansion(tuple(datasets), tuple(steps))


def _own_steps(
    entry: Mapping[str, Any], registry: Registry
) -> list[tuple[Mapping[str, Any], MethodStep, Option]] | None:
    """Return each step of an entry as stated, as resolved and with its option, or None if one is refused."""
    raw_steps = entry.get("steps")
    if not isinstance(raw_steps, list):
        return None
    steps: list[tuple[Mapping[str, Any], MethodStep, Option]] = []
    for raw in raw_steps:
        if not isinstance(raw, Mapping):
            return None
        decision, option = raw.get("decision"), raw.get("option")
        settings, inputs = raw.get("settings", {}), raw.get("inputs", {})
        if not (
            isinstance(decision, str)
            and isinstance(option, str | None)
            and isinstance(settings, Mapping)
            and isinstance(inputs, Mapping)
            and all(isinstance(target, str) for target in inputs.values())
        ):
            return None
        try:
            # The model has resolved this step once and has shown its warnings.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", KnownIssueWarning)
                step = resolve_step(decision, option, settings, registry=registry)
        except ValueError:
            return None
        steps.append((raw, step, registry.decisions[step.decision].options[step.option]))
    return steps


def _one_grid(grids: list[Grid | str]) -> Grid | str:
    return grids[0] if len(set(grids)) == 1 else "unknown"


def _dataset_facts(
    label: str,
    entry: Mapping[str, Any],
    registry: Registry,
    report: Callable[[str, Any], None],
) -> list[Followed] | None:
    """Return what each dataset of an entry gives, or None when the datasets are refused."""
    quantity = entry.get("quantity")
    if not isinstance(quantity, str):
        return None
    try:
        names = resolve_datasets(quantity, entry.get("datasets"), registry=registry)
    except ValueError:
        return None
    try:
        datum = datum_text(entry.get("datum"))
    except ValueError:
        datum = None
    facts: list[Followed] = []
    for name in names:
        dataset = registry.datasets[name]
        report("followed.dataset", DatasetUse(label, entry, name, dataset))
        described = dataset.quantities[quantity]
        level_datum = datum if described.kind == "level" else None
        facts.append(
            Followed(
                Kind(described.kind, described.time, level_datum is not None),
                level_datum,
                "none" if dataset.grid is None else dataset.grid,
            )
        )
    return facts


def _follow_step(
    use: StepUse,
    main: list[Followed],
    visit: Callable[[str], list[Followed]],
    registry: Registry,
    report: Callable[[str, Any], None],
) -> list[Followed]:
    """Return what one step gives, or nothing when that cannot be told."""
    report("followed.step", use)
    step, option = use.step, use.option
    if option.gives != GIVES_PRODUCT:
        return []
    others = {role: visit(target) for role, target in use.inputs.items()}
    if use.unlisted or len(use.main_roles) != 1 or not main or not all(others.values()):
        return []

    by_role = {use.main_roles[0]: main, **others}
    try:
        kind = follow_kind(
            step.decision,
            step.option,
            {role: [facts.kind for facts in found] for role, found in by_role.items()},
            registry=registry,
        )
    except OptionRefused as exc:
        report("followed.kind", KindRefusal(use, str(exc)))
        return []

    datum = by_role[option.datum_from][0].datum if kind.datum else None
    result = option.result_grid
    if result.kind == "input":
        grid = _one_grid([facts.grid for facts in by_role[result.role]])
    elif result.kind == "grid":
        grid = result.grid
    else:
        grid = result.kind
    return [Followed(kind, datum, grid)]


def follow_entries(
    raw_products: Mapping[str, Any], *, registry: Registry, check: _Check | None = None
) -> tuple[dict[str, Followed], list[_Problem]]:
    """Follow each entry from its datasets through its steps, and return what it gives and the problems.

    `check` is asked about each dataset, step, refused kind and entry the walk meets; without it
    there are no problems. An entry whose own dataset or step is already refused is passed over.
    An entry is missing from the result when what it gives cannot be told.
    """
    followed: dict[str, list[Followed]] = {}
    problems: list[_Problem] = []

    def report(scope: str, fact: Any) -> None:
        if check is not None:
            problems.extend(check(scope, fact))

    def visit(label: str) -> list[Followed]:
        if label not in followed:
            followed[label] = []  # an entry that reaches itself stays unknown
            entry = raw_products.get(label)
            if isinstance(entry, Mapping):
                followed[label] = follow(label, entry)
        return followed[label]

    def follow(label: str, entry: Mapping[str, Any]) -> list[Followed]:
        steps = _own_steps(entry, registry)
        datasets, source = entry.get("datasets"), entry.get("input")
        if steps is None or (datasets is None) == (source is None):
            return []
        if datasets is None:
            main = visit(source) if isinstance(source, str) else []
        else:
            main = _dataset_facts(label, entry, registry, report)
            if main is None:
                return []

        has_features = entry.get("features") is not None
        for index, (stated, step, option) in enumerate(steps):
            use = StepUse(label, index, stated, step, option, has_features)
            main = _follow_step(use, main, visit, registry, report)
        report("followed.entry", EntryUse(label, entry, tuple(option for _, _, option in steps)))
        return main

    for label in raw_products:
        if isinstance(label, str):
            visit(label)
    agreed = {
        label: Followed(found[0].kind, found[0].datum, _one_grid([facts.grid for facts in found]))
        for label, found in followed.items()
        if len({(facts.kind, facts.datum) for facts in found}) == 1
    }
    return agreed, problems


class Preserved:
    """A run with the preserved methods: what it was given and what replaced steps of the file.

    `settings` holds, by pair id, the settings only a preserved method has. While the file is
    checked, `steps` gets each replaced step by entry and position, and `pairs` the pair ids of
    each entry's own steps. The list of pairs and the ledger belong to the source tree, so they
    are imported only here.
    """

    def __init__(self, settings: Mapping[str, Mapping[str, Any]] | None, *, registry: Registry) -> None:
        try:
            from hydro_fetch.equivalence import divergence_ledger, method_pairs
        except ModuleNotFoundError as exc:
            raise ProcessingError("the preserved methods run only from a source checkout of hydro-fetch") from exc

        self.registry = registry
        self.settings = settings
        self.listed = method_pairs.load_pairs()
        self.ledger = divergence_ledger.load()
        self.steps: dict[tuple[str, int], MethodStep] = {}
        self.pairs: dict[str, set[str]] = {}


def find_option(name: str, gives: str, *, registry: Registry) -> tuple[str, str] | None:
    """Return the decision and option a name stands for among the supported options that give `gives`.

    The name is an option name alone or `decision=option`. None means no such option. A name alone
    that stands under several decisions is refused with each way to write it.
    """
    decision, qualified, option = name.partition("=")
    if not qualified:
        option = name
    found = [
        (owner, option)
        for owner, body in registry.decisions.items()
        if (not qualified or owner == decision)
        and (entry := body.options.get(option)) is not None
        and entry.state == SUPPORTED
        and entry.gives == gives
    ]
    if len(found) > 1:
        ways = " or ".join(f"{owner}={option}" for owner, _ in found)
        raise ValueError(f"{name!r} is an option of several decisions; write {ways}")
    return found[0] if found else None


def _items(value: Any) -> list[tuple[int, Mapping[str, Any]]]:
    if not isinstance(value, list):
        return []
    return [(index, item) for index, item in enumerate(value) if isinstance(item, Mapping)]


def name_problems(raw: Mapping[str, Any], *, registry: Registry) -> list[_Problem]:
    """Return each name in a wanted result or a set that several decisions share."""
    named: list[tuple[tuple[Any, ...], Any, str]] = []

    def add(loc: tuple[Any, ...], value: Any, gives: str) -> None:
        if isinstance(value, Mapping):
            named.append(((*loc, "name"), value.get("name"), gives))
        else:
            named.append((loc, value, gives))

    for index, group in _items(raw.get("wanted_results")):
        for position, item in _items(group.get("options")):
            add(("wanted_results", index, "options", position, "option"), item.get("option"), GIVES_RESULT)
        alignment = group.get("alignment")
        if isinstance(alignment, Mapping):
            for key in ("method", "reducer"):
                add(("wanted_results", index, "alignment", key), alignment.get(key), GIVES_PRODUCT)
    for index, item in _items(raw.get("comparisons")):
        for position, measure in _items(item.get("measures")):
            add(("comparisons", index, "measures", position, "measure"), measure.get("measure"), GIVES_RESULT)
        matching = item.get("matching")
        if isinstance(matching, Mapping):
            for key in ("method", "reducer"):
                add(("comparisons", index, "matching", key), matching.get(key), GIVES_PRODUCT)

    problems: list[_Problem] = []
    for loc, name, gives in named:
        if not isinstance(name, str):
            continue
        try:
            find_option(name, gives, registry=registry)
        except ValueError as exc:
            problems.append((loc, str(exc), name))
    return problems
