"""Registry checks the model calls, the raw label and choice checks, and the expansion of one entry.

The model hands each choice to the registry of `product` instead of repeating a registry rule.
An entry expands to the datasets it reads, in order without repeats, and to its steps, where the
steps of an input come before the step that uses it and an entry reached twice contributes its
steps once. The keys of the identity are not worked out here.

`follow_entries` follows kind, datum and grid through the steps of each entry, and `find_option`
looks an option up by its name alone.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from hydro_fetch.failures import ProcessingError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import (
    GIVES_PRODUCT,
    GIVES_RESULT,
    SUPPORTED,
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
    "Expansion",
    "Followed",
    "Preserved",
    "check_dataset",
    "check_datum",
    "choice_problems",
    "circle_problems",
    "datum_text",
    "expand",
    "find_option",
    "follow_entries",
    "input_problems",
    "name_problems",
    "resolve_datasets",
    "resolve_step",
]

_NO_DATUM = {"", "none", "null", "unknown"}

_Problem = tuple[tuple[Any, ...], str, Any]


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


def _raw_edges(raw_products: Mapping[str, Any]) -> dict[str, list[tuple[tuple[Any, ...], str]]]:
    """Return each label and where its inputs come from: the entry input and each step input."""
    edges: dict[str, list[tuple[tuple[Any, ...], str]]] = {}
    for label, entry in raw_products.items():
        if not isinstance(label, str) or not isinstance(entry, Mapping):
            continue
        targets: list[tuple[tuple[Any, ...], str]] = []
        source = entry.get("input")
        if isinstance(source, str):
            targets.append((("input",), source))
        steps = entry.get("steps")
        if isinstance(steps, list):
            for index, step in enumerate(steps):
                if not isinstance(step, Mapping):
                    continue
                inputs = step.get("inputs")
                if isinstance(inputs, Mapping):
                    for role, target in inputs.items():
                        if isinstance(target, str):
                            targets.append((("steps", index, "inputs", role), target))
        edges[label] = targets
    return edges


def input_problems(raw_products: Mapping[str, Any]) -> list[tuple[tuple[Any, ...], str, Any]]:
    """Return each unknown label named as an entry input or as a step input."""
    labels = {label for label in raw_products if isinstance(label, str)}
    problems: list[tuple[tuple[Any, ...], str, Any]] = []
    for label, targets in _raw_edges(raw_products).items():
        for where, target in targets:
            if target not in labels:
                problems.append(((label, *where), f"unknown input label {target!r}", target))
    return problems


def circle_problems(raw_products: Mapping[str, Any]) -> list[tuple[tuple[Any, ...], str, Any]]:
    """Return each circle of entries that reach themselves through their inputs."""
    edges = _raw_edges(raw_products)
    state: dict[str, int] = {}
    path: list[str] = []
    problems: list[tuple[tuple[Any, ...], str, Any]] = []

    def visit(label: str) -> None:
        state[label] = 1
        path.append(label)
        for where, target in edges[label]:
            if target not in edges:
                continue
            if state.get(target) == 1:
                cycle = path[path.index(target) :] + [target]
                problems.append(
                    ((label, *where), f"an entry reaches itself through its inputs: {' -> '.join(cycle)}", target)
                )
            elif target not in state:
                visit(target)
        path.pop()
        state[label] = 2

    for label in edges:
        if label not in state:
            visit(label)
    return problems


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
    problems: list[_Problem],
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
        if dataset.grid is None and not entry.get("stations"):
            problems.append(
                (
                    (label,),
                    f"entry {label!r}: dataset {name!r} has no grid, so the entry needs a station",
                    entry.get("stations"),
                )
            )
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
    label: str,
    index: int,
    stated: Mapping[str, Any],
    step: MethodStep,
    option: Option,
    main: list[Followed],
    visit: Callable[[str], list[Followed]],
    registry: Registry,
    problems: list[_Problem],
) -> list[Followed]:
    """Check one step and return what it gives, or nothing when that cannot be told."""
    where = (label, "steps", index)
    named = f"entry {label!r}, {step.decision}={step.option}"
    if option.gives != GIVES_PRODUCT:
        problems.append((where, f"{named}: the option gives a result, not a product", stated))
        return []

    for name, value in stated.get("settings", {}).items():
        if option.settings[name].supplied:
            problems.append(
                ((*where, "settings", name), f"{named}: the request fills in {name!r}; the file must not", value)
            )

    inputs = stated.get("inputs", {})
    roles = set(option.margins)
    unlisted = sorted(set(inputs) - roles)
    for role in unlisted:
        problems.append(
            (
                (*where, "inputs", role),
                f"{named}: the option lists no role {role!r}; its roles are {sorted(roles)}",
                inputs[role],
            )
        )
    main_roles = sorted(roles - set(inputs))
    if len(main_roles) != 1:
        problems.append(
            (
                where,
                f"{named}: the step must leave exactly one role for the main input and leaves {main_roles}",
                dict(inputs),
            )
        )
    others = {role: visit(target) for role, target in inputs.items()}
    if unlisted or len(main_roles) != 1 or not main or not all(others.values()):
        return []

    main_role = main_roles[0]
    by_role = {main_role: main, **others}
    try:
        kind = follow_kind(
            step.decision,
            step.option,
            {role: [facts.kind for facts in found] for role, found in by_role.items()},
            registry=registry,
        )
    except OptionRefused as exc:
        problems.append((where, f"{named}: {exc}", stated))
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
    raw_products: Mapping[str, Any], *, registry: Registry
) -> tuple[dict[str, Followed], list[_Problem]]:
    """Follow each entry from its datasets through its steps, and return what it gives and the problems.

    An entry whose own dataset or step is already refused is passed over. An entry is missing from
    the result when what it gives cannot be told.
    """
    followed: dict[str, list[Followed]] = {}
    problems: list[_Problem] = []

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
            main = _dataset_facts(label, entry, registry, problems)
            if main is None:
                return []

        has_features = entry.get("features") is not None
        for index, (stated, step, option) in enumerate(steps):
            if option.features is not None and not has_features:
                problems.append(
                    (
                        (label, "steps", index),
                        f"entry {label!r}, {step.decision}={step.option}: the step needs a feature file",
                        stated,
                    )
                )
            main = _follow_step(label, index, stated, step, option, main, visit, registry, problems)
        if has_features and all(option.features is None for _, _, option in steps):
            problems.append(
                (
                    (label, "features"),
                    f"entry {label!r}: no step uses the feature file",
                    entry.get("features"),
                )
            )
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


def _replaced_step(
    label: str,
    index: int,
    raw: Any,
    preserved: Preserved,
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
    where = (label, "steps", index)
    found = registry.decisions.get(decision)
    name = found.default if option is None and found is not None else option
    current = None if found is None or name is None else found.options.get(name)
    if current is None or current.state != SUPPORTED:
        try:
            resolve_step(decision, option, settings, registry=registry)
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
            resolve_step(decision, option, stated, registry=registry)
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


def choice_problems(
    raw_products: Mapping[str, Any], *, registry: Registry, preserved: Preserved | None = None
) -> list[_Problem]:
    """Return each entry whose steps do not fit its kinds, roles, stations or features.

    With `preserved` the paired steps are replaced first, and the refusals of each step are
    returned here too, since the model then checks the form of a step alone.
    """
    if preserved is None:
        return follow_entries(raw_products, registry=registry)[1]
    problems: list[_Problem] = []
    replaced: dict[str, Any] = {}
    for label, entry in raw_products.items():
        steps = entry.get("steps") if isinstance(entry, Mapping) else None
        if isinstance(label, str) and isinstance(steps, list):
            entry = {
                **entry,
                "steps": [_replaced_step(label, i, raw, preserved, problems) for i, raw in enumerate(steps)],
            }
        replaced[label] = entry
    return [*problems, *follow_entries(replaced, registry=registry)[1]]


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
