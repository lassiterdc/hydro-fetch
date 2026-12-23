"""What it takes for stored data to satisfy a request, declared as data.

This module declares and describes. It never decides whether a stored artifact serves a
request: the code that queries a store compares the two against the declared values.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from hydro_fetch.product.identity import Identity, MethodStep
from hydro_fetch.product.options import (
    DEPENDENCE,
    DEPENDENCE_ARMS,
    SUPPORTED,
    OptionRefused,
    Registry,
    load_registry,
)
from hydro_fetch.product.profile import AxisRole, Profile, load_profile

__all__ = [
    "CLASS_EXCEPTIONS",
    "RelationDeclaration",
    "StoreDescription",
    "StoreRecord",
    "declare_relation",
    "describe_store",
]

# A stored product class satisfies only a request for the same class, apart from the
# (stored class, requested class) pairs listed here.
CLASS_EXCEPTIONS: frozenset[tuple[str, str]] = frozenset()


@dataclass(frozen=True)
class RelationDeclaration:
    """The declared values a comparison of a stored product with a request reads.

    `fields` gives each record field's subsumption and `axis_roles` each role's entry, with its
    relation and extent kind. `settings` gives the relation of each registered setting, keyed by
    (decision, option, setting). `window_dependence` gives, for each arm, whether values depend
    on the window processed, and `arm_axes` names the axis roles each arm speaks of: where an
    arm is dependent, a stored extent on those axes satisfies only an equal one.
    """

    fields: Mapping[str, str]
    axis_roles: Mapping[str, AxisRole]
    settings: Mapping[tuple[str, str, str], str]
    class_exceptions: frozenset[tuple[str, str]]
    window_dependence: Mapping[str, str]
    arm_axes: Mapping[str, tuple[str, ...]]


def _arm_axes(profile: Profile) -> Mapping[str, tuple[str, ...]]:
    temporal, spatial = DEPENDENCE_ARMS
    roles = profile.axis_roles.values()
    return MappingProxyType(
        {
            temporal: tuple(role.name for role in roles if role.standard_name == "time"),
            spatial: tuple(role.name for role in roles if role.extent_kind == "area"),
        }
    )


def _window_dependence(steps: Iterable[MethodStep], registry: Registry) -> Mapping[str, str]:
    """Return the strongest value per arm among the options of `steps`."""
    strongest = dict.fromkeys(DEPENDENCE_ARMS, DEPENDENCE[0])
    for step in steps:
        decision = registry.decisions.get(step.decision)
        option = None if decision is None else decision.options.get(step.option)
        if option is None or option.state != SUPPORTED:
            raise OptionRefused(step.decision, step.option, "no supported option declares its window dependence")
        for arm, value in option.window_dependence.items():
            strongest[arm] = max(strongest[arm], value, key=DEPENDENCE.index)
    return MappingProxyType(strongest)


def declare_relation(
    steps: Sequence[MethodStep] = (),
    *,
    profile: Profile | None = None,
    registry: Registry | None = None,
) -> RelationDeclaration:
    """Return the relation declaration for a product made by `steps`.

    Raises OptionRefused for a step whose option the registry does not list as supported.
    """
    profile = profile or load_profile()
    registry = registry or load_registry()
    return RelationDeclaration(
        fields=MappingProxyType({name: entry.subsumption for name, entry in profile.fields.items()}),
        axis_roles=profile.axis_roles,
        settings=MappingProxyType(
            {
                (decision, name, setting): declared.relation
                for decision, entry in registry.decisions.items()
                for name, option in entry.options.items()
                for setting, declared in option.settings.items()
            }
        ),
        class_exceptions=CLASS_EXCEPTIONS,
        window_dependence=_window_dependence(steps, registry),
        arm_axes=_arm_axes(profile),
    )


@dataclass(frozen=True)
class StoreRecord:
    """What one stored artifact holds: its path, class, variables, extent and identity."""

    path: str
    product_class: str
    variables: tuple[str, ...]
    extent: Mapping[str, Any]
    identity: Identity


@dataclass(frozen=True)
class StoreDescription:
    """An index of a store's records, ordered by path.

    It only speeds up finding artifacts. It can be stale, so it is never authoritative: what an
    artifact holds is read from the artifact.
    """

    records: tuple[StoreRecord, ...]
    authoritative: bool = field(default=False, init=False)


def describe_store(records: Iterable[StoreRecord]) -> StoreDescription:
    """Return the non-authoritative description of the store holding `records`."""
    return StoreDescription(tuple(sorted(records, key=lambda record: record.path)))
