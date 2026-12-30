"""Registry checks the model calls, the raw label checks, and the expansion of one entry.

The model hands each choice to the registry of `product` instead of repeating a registry rule.
An entry expands to the datasets it reads, in order without repeats, and to its steps, where the
steps of an input come before the step that uses it and an entry reached twice contributes its
steps once. The keys of the identity are not worked out here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import Registry, resolve, resolve_source

__all__ = [
    "Expansion",
    "check_dataset",
    "check_datum",
    "circle_problems",
    "expand",
    "input_problems",
    "resolve_datasets",
    "resolve_step",
]


class Expansion(NamedTuple):
    """The datasets an entry reads, in order without repeats, and its steps in order."""

    datasets: tuple[str, ...]
    steps: tuple[MethodStep, ...]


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
