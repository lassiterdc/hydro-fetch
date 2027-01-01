"""What it takes for stored data to satisfy a request, declared as data.

This module declares and describes. It never decides whether a stored artifact serves a
request: the code that queries a store compares the two against the declared values.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any

from hydro_fetch.markers import replaces
from hydro_fetch.product.container import FIELD_PREFIX
from hydro_fetch.product.emit import recorded_days
from hydro_fetch.product.identity import Identity, MethodStep
from hydro_fetch.product.names import SIDECAR_SUFFIX
from hydro_fetch.product.options import (
    DEPENDENCE,
    DEPENDENCE_ARMS,
    GIVES_PRODUCT,
    SUPPORTED,
    OptionRefused,
    Registry,
    load_registry,
)
from hydro_fetch.product.profile import AxisRole, Profile, load_profile
from hydro_fetch.product.projection import ProjectionError, open_file
from hydro_fetch.product.record import ROOT_ID
from hydro_fetch.product.result import is_result_record

__all__ = [
    "CLASS_EXCEPTIONS",
    "RelationDeclaration",
    "StoreDescription",
    "StoreRecord",
    "declare_relation",
    "describe_store",
    "read_store_entry",
    "stored_files",
]

# A stored product class satisfies only a request for the same class, apart from the
# (stored class, requested class) pairs listed here.
CLASS_EXCEPTIONS: frozenset[tuple[str, str]] = frozenset()

# The part of a field that a comparison reads when it is not the whole field: the days the
# requested periods need, the options used and the shared code, or the files a request needs.
SCOPES: Mapping[str, str] = MappingProxyType(
    {
        "lost_days": "requested_days",
        "value_versions": "used_options_and_shared",
        "source_files": "needed_files",
    }
)

# The day, relative to a listed day, whose period the file of that listed day still holds: a
# stamp that ends an interval at 00:00 closes the last period of the day before, so the file of
# a listed day holds the last period of the day before it, and is needed when that day is not
# listed.
LOST_DAY_FILES: Mapping[str, int | None] = MappingProxyType(
    {
        "interval_start": None,
        "interval_end": -1,
        "instantaneous": None,
    }
)


@dataclass(frozen=True)
class RelationDeclaration:
    """The declared values a comparison of a stored product with a request reads.

    `fields` gives each record field's subsumption and `axis_roles` each role's entry, with its
    relation and extent kind. `settings` gives the relation of each registered setting, keyed by
    (decision, option, setting). `window_dependence` gives, for each arm, whether values depend
    on the window processed, and `arm_axes` names the axis roles each arm speaks of: where an
    arm is dependent, a stored extent on those axes satisfies only an equal one. `scopes` gives,
    for a field compared over part of itself, the part that is compared, and `lost_day_files`
    gives for each time stamp position the day whose period the file of a listed day still holds.
    """

    fields: Mapping[str, str]
    axis_roles: Mapping[str, AxisRole]
    settings: Mapping[tuple[str, str, str], str]
    class_exceptions: frozenset[tuple[str, str]]
    window_dependence: Mapping[str, str]
    arm_axes: Mapping[str, tuple[str, ...]]
    scopes: Mapping[str, str]
    lost_day_files: Mapping[str, int | None]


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
        if option.gives != GIVES_PRODUCT:
            raise OptionRefused(
                step.decision, step.option, f"option {step.option!r} gives a result and is not a step of a product"
            )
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
        scopes=SCOPES,
        lost_day_files=LOST_DAY_FILES,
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


def _root(document: Mapping[str, Any]) -> Mapping[str, Any]:
    return next((entity for entity in document["@graph"] if entity.get("@id") == ROOT_ID), {})


def read_store_entry(path: str | Path) -> StoreRecord | None:
    """Return the store entry of the finished product at `path`, and none for a result.

    The entry holds the product's path, class, variables, extent and identity, read from the
    product and its record. A file that is a result is left out of a store description.
    """
    with open_file(path) as opened:
        if opened.sort == "result":
            return None
        if opened.record is None:
            raise ProjectionError(f"{path}: carries no record to describe")
        root = _root(opened.record)
        try:
            product_class = json.loads(root["product_class"])
            extent = json.loads(root["retrieved_span"])
            identity = Identity.from_fields(root["source_list"], root["step_list"])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProjectionError(f"{path}: its record does not describe a product: {exc}") from exc
        variables = tuple(
            sorted(str(name) for name in opened.values.data_vars if not str(name).startswith(FIELD_PREFIX))
        )
    return StoreRecord(
        path=str(path),
        product_class=product_class,
        variables=variables,
        extent=extent,
        identity=identity,
    )


def _sidecar_is_result(path: Path) -> bool:
    """Whether the record beside `path` states that the file is a result."""
    try:
        document = json.loads((path.parent / (path.name + SIDECAR_SUFFIX)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return is_result_record(document)


def _meets(path: Path, days: tuple[date, date], profile: Profile) -> bool:
    """Whether the span that the record beside `path` states meets `days`."""
    try:
        document = json.loads((path.parent / (path.name + SIDECAR_SUFFIX)).read_text(encoding="utf-8"))
        root = _root(document)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ProjectionError(f"{path}: cannot read its record: {exc}") from exc
    span = recorded_days(root, path, profile=profile)
    return span is not None and span[0] <= days[1] and span[1] >= days[0]


@replaces(
    "_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py:39-52",
    pair_id="stored-year-listing",
)
def stored_files(folder: str | Path, *, days: tuple[date, date] | None = None) -> list[Path]:
    """Return the finished products of `folder`, in name order.

    Given `days`, a first and a last UTC day, only the products whose recorded span meets them
    are returned; a product whose record names no day is then left out.

    A product is finished when its record stands beside it. Names beginning with a dot are
    passed over, so a temporary name and a product kept aside under ``.hydro-fetch`` are never
    found. A result is left out: it is no product of a store.
    """
    base = Path(folder)
    try:
        entries = sorted(base.iterdir(), key=lambda entry: entry.name)
    except FileNotFoundError:
        return []
    finished: list[Path] = []
    for entry in entries:
        name = entry.name
        if name.startswith(".") or name.endswith(SIDECAR_SUFFIX):
            continue
        if entry.with_name(name + SIDECAR_SUFFIX).exists() and not _sidecar_is_result(entry):
            finished.append(entry)
    if days is None:
        return finished
    profile = load_profile()
    return [entry for entry in finished if _meets(entry, days, profile)]
