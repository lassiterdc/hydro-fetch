"""The facts of a product a result reads, and the rules that say whether products fit a result.

`facts_of_entry` takes the facts from a product entry of a project and `facts_of_files` from the
records of a finished product. The rules take `Facts` alone, so both sources get the same answer.
No values are read.

A set of a request holds products against one baseline. A pair of entries is checked while the
project is resolved. A product of another store is known only by its record, so `check_sets`
reads the stores and checks the pairs that hold one.

With an alignment, each compared product is judged by itself against the periods the leading
product asks for. The bounds of the periods decide, and they follow from the time steps and the
first periods.
"""

from __future__ import annotations

import json
import math
import re
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas

from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.product.container import ContainerError
from hydro_fetch.product.emit import span_days
from hydro_fetch.product.options import (
    GIVES_PRODUCT,
    GIVES_RESULT,
    Kind,
    KnownIssueWarning,
    OptionRefused,
    Registry,
    check_products,
    check_role_counts,
    follow_kind,
    load_registry,
    resolve,
)
from hydro_fetch.product.projection import ProjectionError, open_file
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID
from hydro_fetch.query.entries import find_option, follow_entries

if TYPE_CHECKING:
    from hydro_fetch.query.request import Request

__all__ = [
    "AS_IT_IS",
    "REDUCE",
    "Alignment",
    "Answer",
    "Facts",
    "TimeAxis",
    "check_choices",
    "check_list",
    "check_pair",
    "check_result",
    "check_sets",
    "check_wanted",
    "facts_of_entry",
    "facts_of_files",
    "facts_of_request",
    "time_operation",
]

# The check of a wanted result needs no days of the request: the bounds of periods follow from the
# time steps, and months and years are compared over these four years, which hold a leap year.
_ANY_DAYS = (date(2000, 1, 1), date(2003, 12, 31))

# What `time_operation` decides.
AS_IT_IS = "as it is"
REDUCE = "reduce"

_NOT_APPLICABLE = "not applicable"
_NO_KIND = "none"
_OFFSET_CLOCK = re.compile(r"^[+-]\d{2}:\d{2}$")
_TICK = timedelta(microseconds=1)
_DAYS_IN_MONTH = 30.44
_STEP = re.compile(
    r"^P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)W)?(?:(\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?$"
)


@dataclass(frozen=True)
class Facts:
    """What the rules know of one product.

    `time` is ``instant`` or ``period``. `first` is the start of the first period in UTC, or the
    first instant. `days` is the first and last UTC day the product holds. `kind` and `unit` are
    None when the kind of the product cannot be told. `reduced` says in an answer that the
    reducer applies to the product.
    """

    name: str
    kind: str | None
    time: str | None
    unit: str | None
    datum: str | None
    product_class: str
    timestep: str
    first: datetime
    days: tuple[date, date]
    stations: frozenset[str] = frozenset()
    complete: bool = True
    reduced: bool = False


@dataclass(frozen=True)
class Alignment:
    """What brings a comparison together: the leading product, the method and the reducer.

    Each of the three is stated; None stands for one left out, which is refused.
    """

    to: Facts | None
    method: str | None
    reducer: str | None
    method_settings: Mapping[str, Any] = field(default_factory=dict)
    reducer_settings: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Answer:
    """The problems, each product after the alignment, and those with an incomplete history.

    `listed` is the number of products of a checked list, the refused ones included.
    """

    problems: tuple[Problem, ...]
    products: Mapping[str, tuple[Facts, ...]]
    further: tuple[Facts, ...]
    incomplete: tuple[str, ...]
    listed: int = 0


# Time steps.


@dataclass(frozen=True)
class _Steps:
    """The periods of one product: `months` calendar months each, or `length` each."""

    months: int
    length: timedelta
    first: datetime

    @property
    def nominal(self) -> timedelta:
        return timedelta(days=self.months * _DAYS_IN_MONTH) if self.months else self.length

    def index(self, at: datetime) -> int:
        """Return the number of the period that holds `at`."""
        if not self.months:
            return (at - self.first) // self.length
        return ((at.year - self.first.year) * 12 + at.month - self.first.month) // self.months

    def start(self, number: int) -> datetime:
        if not self.months:
            return self.first + number * self.length
        year, month = divmod(self.first.year * 12 + self.first.month - 1 + number * self.months, 12)
        return datetime(year, month + 1, 1)


def _steps(facts: Facts | TimeAxis) -> _Steps:
    """Return the periods of a product, or raise ValueError for a time step that has no bounds."""
    found = _STEP.match(facts.timestep)
    if found is not None:
        years, months, weeks, days, hours, minutes, seconds = (float(part or 0) for part in found.groups())
        calendar = int(years) * 12 + int(months)
        length = timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
        if bool(calendar) != bool(length):
            return _Steps(calendar, length, facts.first)
    raise ValueError(f"the time step {facts.timestep!r} gives no bounds of periods")


def _relations(wanted: _Steps, given: _Steps, window: tuple[datetime, datetime]) -> set[str]:
    """Return how the periods of `given` lie in the wanted periods of the window.

    ``same``: a wanted period has the bounds of one given period. ``several``: it takes from
    several. ``part``: it is a smaller part of one.
    """
    found: set[str] = set()
    begin, end = window
    # The loop runs over the longer periods, so its length stays small.
    if wanted.nominal >= given.nominal:
        for number in range(wanted.index(begin), wanted.index(end - _TICK) + 1):
            low, high = wanted.start(number), wanted.start(number + 1)
            other = given.index(low)
            start, stop = given.start(other), given.start(other + 1)
            if stop < high:
                found.add("several")
            else:
                found.add("same" if (start, stop) == (low, high) else "part")
        return found
    for number in range(given.index(begin), given.index(end - _TICK) + 1):
        low, high = given.start(number), given.start(number + 1)
        other = wanted.index(low)
        if wanted.start(other) < low:
            found.add("several")
            other += 1
        if wanted.start(other + 1) <= high:
            found.add("same" if (wanted.start(other), wanted.start(other + 1)) == (low, high) else "part")
    return found


def _window(wanted: _Steps, given: _Steps) -> tuple[datetime, datetime]:
    """Return the span over which the periods are compared.

    Two fixed steps repeat after one common cycle. Months and years are compared over the same
    four years every time, so that no span asked for and no missing file changes the answer.
    """
    if wanted.months or given.months:
        first, last = _ANY_DAYS
        return datetime.combine(first, time()), datetime.combine(last + timedelta(days=1), time())
    cycle = math.lcm(wanted.length // _TICK, given.length // _TICK)
    return given.first, given.first + cycle * _TICK


# Two time axes.


@dataclass(frozen=True)
class TimeAxis:
    """One time axis: its time step, ``instant`` or ``period``, and the start of its first period."""

    timestep: str
    time: str
    first: datetime


def time_operation(
    given: TimeAxis,
    wanted: TimeAxis,
    *,
    kind: str,
    reduced_kind: Callable[[], str] | None,
    name: str,
) -> str:
    """Decide how values on the axis `given` are brought to the axis `wanted`, or raise ValueError.

    `AS_IT_IS` means that no wanted period takes from more than one given period, or that
    readings are taken at the wanted stamps. `REDUCE` means that the reducer makes every period.
    `reduced_kind` returns the kind the reducer gives, and is None without a reducer; it is
    called only where the reducer has to be applied. `name` names the wanted axis in a refusal.
    """
    steps = _steps(given)
    wanted_steps = _steps(wanted)
    if wanted.time == "instant":
        if given.time == "instant":
            return AS_IT_IS
        raise ValueError(f"values over periods stand beside {name} at an instant")
    needs_reducer = (
        f"a reducer is needed: a period of {wanted.timestep} takes from several values of {given.timestep} for {name}"
    )
    if given.time == "instant":
        if wanted_steps.nominal <= steps.nominal:
            raise ValueError(f"readings at an instant stand beside {name} over periods")
        if reduced_kind is None:
            raise ValueError(needs_reducer)
        reduced_kind()
        return REDUCE
    found = _relations(wanted_steps, steps, _window(wanted_steps, steps))
    if "part" in found and kind == "level":
        raise ValueError(f"the level would be held over the shorter periods of {name}")
    if "several" not in found:
        return AS_IT_IS
    if reduced_kind is None:
        raise ValueError(needs_reducer)
    result = reduced_kind()
    if len(found) > 1 and result != kind:
        raise ValueError(f"over the periods of {name} it would hold two kinds, {kind} and {result}")
    return REDUCE


# The alignment.


@dataclass(frozen=True)
class _Plan:
    """The checked parts of an alignment: the leading product and the reducer of the registry."""

    leader: Facts
    steps: _Steps
    decision: str
    reducer: str
    role: str


# The decision that holds the options of each part of an alignment.
DECISION_OF_PART = {"method": "spatial_method", "reducer": "temporal_reducer"}


def _choice(
    name: str | None,
    settings: Mapping[str, Any],
    part: str,
    registry: Registry,
    problems: list[Problem],
) -> tuple[str, str] | None:
    """Check the method or the reducer by the registry like any other choice of its decision."""
    where = f"alignment.{part}"
    if name is None:
        problems.append(Problem(where, f"an alignment states its {part}", name))
        return None
    try:
        found = find_option(name, GIVES_PRODUCT, registry=registry)
        if found is None:
            raise ValueError("the registry holds no such option for a product")
        if found[0] != DECISION_OF_PART[part]:
            raise ValueError(f"the {part} of an alignment is an option of {DECISION_OF_PART[part]}")
        resolve(*found, dict(settings), registry=registry)
    except ValueError as exc:
        problems.append(Problem(where, str(exc), name))
        return None
    if part == "reducer" and len(registry.decisions[found[0]].options[found[1]].margins) != 1:
        problems.append(Problem(where, "a reducer takes one input", name))
        return None
    return found


def _plan(alignment: Alignment, registry: Registry, problems: list[Problem]) -> _Plan | None:
    method = _choice(alignment.method, alignment.method_settings, "method", registry, problems)
    found = _choice(alignment.reducer, alignment.reducer_settings, "reducer", registry, problems)
    leader = alignment.to
    if leader is None:
        problems.append(Problem("alignment.to", "an alignment states the product that gives the time step", leader))
        return None
    if leader.time is None:
        problems.append(Problem(leader.name, "whether its values are at an instant or over a period is unknown", None))
        return None
    try:
        steps = _steps(leader)
    except ValueError as exc:
        problems.append(Problem(leader.name, str(exc), leader.timestep))
        return None
    if method is None or found is None:
        return None
    decision, reducer = found
    roles = list(registry.decisions[decision].options[reducer].margins)
    if len(roles) != 1:
        problems.append(Problem("alignment.reducer", "a reducer takes one input", alignment.reducer))
        return None
    return _Plan(leader, steps, decision, reducer, roles[0])


def _reduced(facts: Facts, plan: _Plan, registry: Registry) -> Facts:
    """Return what the reducer gives for a product, or raise ValueError."""
    given = Kind(facts.kind, facts.time, facts.datum is not None)
    result = follow_kind(plan.decision, plan.reducer, {plan.role: given}, registry=registry)
    unit = facts.unit
    if result.kind != facts.kind:
        if unit != registry.units[facts.kind]:
            raise ValueError(
                f"the {facts.kind} becomes a {result.kind}, which needs it in {registry.units[facts.kind]!r}; "
                f"its unit is {unit!r}"
            )
        unit = registry.units[result.kind]
    return replace(
        facts,
        kind=result.kind,
        time=result.time,
        unit=unit,
        datum=facts.datum if result.datum else None,
        reduced=True,
    )


def _after(facts: Facts, plan: _Plan, registry: Registry) -> Facts:
    """Return a product as it is after the alignment, or raise ValueError."""
    leader = plan.leader
    operation = time_operation(
        TimeAxis(facts.timestep, facts.time, facts.first),
        TimeAxis(leader.timestep, leader.time, leader.first),
        kind=facts.kind,
        reduced_kind=lambda: _reduced(facts, plan, registry).kind,
        name=repr(leader.name),
    )
    if leader.time == "instant":
        return facts
    on_leader = {"timestep": leader.timestep, "first": leader.first}
    if operation == AS_IT_IS:
        return replace(facts, **on_leader)
    return replace(_reduced(facts, plan, registry), **on_leader)


def _align(
    products: Sequence[Facts],
    plan: _Plan | None,
    registry: Registry,
    problems: list[Problem],
) -> list[Facts | None]:
    """Return each compared product after the alignment, or None for one that is refused."""
    out: list[Facts | None] = []
    for facts in products:
        if facts.kind is None or facts.time is None:
            problems.append(Problem(facts.name, "the kind of the product is missing", facts.kind))
            out.append(None)
            continue
        if plan is None:
            out.append(facts)
            continue
        try:
            out.append(_after(facts, plan, registry))
        except ValueError as exc:
            problems.append(Problem(facts.name, str(exc), facts.timestep))
            out.append(None)
    return out


# Products against each other.


_COMPARED = (
    ("unit", "unit"),
    ("kind", "kind"),
    ("datum", "datum"),
    ("time", "instant or period"),
    ("product_class", "product class"),
)


def _compare(reference: Facts, products: Sequence[Facts], problems: list[Problem]) -> None:
    for facts in products:
        for name, label in _COMPARED:
            value, expected = getattr(facts, name), getattr(reference, name)
            if value != expected:
                problems.append(
                    Problem(facts.name, f"its {label} differs from {expected!r} of {reference.name!r}", value)
                )


def _incomplete(products: Sequence[Facts]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(facts.name for facts in products if not facts.complete))


def check_list(
    products: Sequence[Facts],
    alignment: Alignment | None,
    *,
    registry: Registry | None = None,
) -> Answer:
    """Check a list of products once: each after the alignment, and each against the others.

    The answer can be given to `check_result` as `further`, with the same alignment.
    """
    registry = registry or load_registry()
    problems: list[Problem] = []
    if alignment is None and len(products) > 1:
        problems.append(Problem("alignment", "two or more products are compared, so an alignment is needed", None))
        return Answer(tuple(problems), {}, tuple(products), _incomplete(products), len(products))
    plan = None if alignment is None else _plan(alignment, registry, problems)
    if alignment is not None and plan is None:
        return Answer(tuple(problems), {}, tuple(products), _incomplete(products), len(products))
    aligned = [facts for facts in _align(products, plan, registry, problems) if facts is not None]
    if aligned:
        _compare(aligned[0], aligned[1:], problems)
    return Answer(tuple(problems), {}, tuple(aligned), _incomplete(products), len(products))


def check_result(
    products: Mapping[str, Facts | Sequence[Facts]],
    option: str,
    settings: Mapping[str, Any],
    periods: Any,
    smallest_share: float,
    *,
    further: Sequence[Facts] | Answer = (),
    alignment: Alignment | None = None,
    registry: Registry | None = None,
) -> Answer:
    """Check one result: the option, its settings and whether the products fit it and each other.

    `products` maps each role to its product or products. `further` holds listed products that are
    held against them, or the answer of `check_list` for such a list. Nothing is raised for a
    refusal: the answer holds every problem.
    """
    registry = registry or load_registry()
    by_role = {role: (value,) if isinstance(value, Facts) else tuple(value) for role, value in products.items()}
    checked_list = further if isinstance(further, Answer) else None
    listed = checked_list.further if checked_list is not None else tuple(further)
    every = [facts for values in by_role.values() for facts in values]
    from_list = () if checked_list is None else checked_list.incomplete
    incomplete = tuple(dict.fromkeys((*_incomplete(every), *from_list, *_incomplete(listed))))
    problems: list[Problem] = [] if checked_list is None else list(checked_list.problems)

    def answer(role_products: Mapping[str, tuple[Facts, ...]], held: Sequence[Facts]) -> Answer:
        return Answer(tuple(problems), role_products, tuple(held), incomplete)

    if periods is None or (isinstance(periods, Sequence) and not periods):
        problems.append(Problem("periods", "a result states its periods", periods))
    if not 0 <= smallest_share <= 1:
        problems.append(Problem("smallest_share", "must be a share from 0 to 1", smallest_share))
    try:
        found = find_option(option, GIVES_RESULT, registry=registry)
        if found is None:
            raise ValueError("the registry holds no such option for a result")
    except ValueError as exc:
        problems.append(Problem("option", str(exc), option))
        return answer(by_role, listed)
    decision, name = found
    try:
        resolve(decision, name, dict(settings), registry=registry)
    except OptionRefused as exc:
        problems.append(Problem(f"{decision}={name}", str(exc), dict(settings)))

    entry = registry.decisions[decision].options[name]
    asked = [role for role in by_role if role in entry.roles and any(row.accepts[role] for row in entry.kinds)]
    compared = [facts for role in asked for facts in by_role[role]]
    # A refused product of a checked list was still listed, so the alignment is not unused.
    needed = len(compared) + (len(listed) if checked_list is None else checked_list.listed) > 1
    plan = None
    if needed:
        if alignment is None:
            problems.append(Problem("alignment", "two or more products are compared, so an alignment is needed", None))
            return answer(by_role, listed)
        # The problems of the alignment itself stand in the answer of a checked list already.
        own: list[Problem] = []
        plan = _plan(alignment, registry, own)
        problems.extend(item for item in own if item not in problems)
        if plan is None:
            return answer(by_role, listed)
    elif alignment is not None:
        received = {"method": alignment.method, "reducer": alignment.reducer}
        problems.append(Problem("alignment", "it is unused, because one product is asked for its kind", received))

    aligned_roles: dict[str, tuple[Facts, ...]] = dict(by_role)
    refused = False
    for role in asked:
        aligned = _align(by_role[role], plan, registry, problems)
        refused = refused or None in aligned
        aligned_roles[role] = tuple(facts for facts in aligned if facts is not None)
    if checked_list is None:
        listed = tuple(facts for facts in _align(listed, plan, registry, problems) if facts is not None)

    held = [facts for role in asked for facts in aligned_roles[role]]
    others = [*held, *listed]
    if others:
        leading = None if plan is None else plan.leader.name
        reference = next((facts for facts in held if facts.name == leading), others[0])
        _compare(reference, [facts for facts in others if facts is not reference], problems)
    stations = frozenset().union(*(facts.stations for facts in held))
    if held:
        # A compared series needs a station of the reference, a listed one a station of any compared.
        expected = [(facts, reference.stations) for facts in held if facts is not reference]
        for facts, wanted in (*expected, *((facts, stations) for facts in listed)):
            if wanted and not facts.stations & wanted:
                problems.append(
                    Problem(facts.name, "it has none of the stations or features compared", sorted(facts.stations))
                )

    if not refused:
        # A role that accepts any kind still counts its products, whatever is known of them.
        given = {
            role: [
                Kind(facts.kind or "rate", facts.time or "period", facts.datum is not None)
                for facts in aligned_roles[role]
            ]
            for role in by_role
        }
        try:
            check_products(decision, name, given, registry=registry)
        except OptionRefused as exc:
            names = ", ".join(facts.name for role in asked for facts in by_role[role])
            problems.append(Problem(names or f"{decision}={name}", str(exc), name))
    else:
        # A wrong number of products is reported beside the refused product, not only after it.
        try:
            check_role_counts(decision, name, {role: len(by_role[role]) for role in by_role}, registry=registry)
        except OptionRefused as exc:
            problems.append(Problem(f"{decision}={name}", str(exc), name))
    return answer(aligned_roles, listed)


# The two sources of facts.


def facts_of_entry(
    label: str,
    products: Mapping[str, Any],
    days: tuple[date, date],
    *,
    features: Sequence[str] = (),
    registry: Registry | None = None,
) -> Facts:
    """Return the facts of the entry `label` of the raw product entries of a project.

    `days` is the first and last day the entry is made for and `features` the names in its feature
    file. An entry has the unit the registry gives its kind, and its periods begin at 00:00 UTC.
    """
    registry = registry or load_registry()
    entry = products[label]
    followed = follow_entries(products, registry=registry)[0].get(label)
    stations, source, seen = entry.get("stations"), entry, {label}
    while not stations and (name := source.get("input")) in products and name not in seen:
        seen.add(name)
        source = products[name]
        stations = source.get("stations")
    first = days[0]
    if entry["timestep"].endswith("Y"):
        first = first.replace(month=1, day=1)
    elif "T" not in entry["timestep"] and entry["timestep"].endswith("M"):
        first = first.replace(day=1)
    return Facts(
        name=label,
        kind=None if followed is None else followed.kind.kind,
        time=None if followed is None else followed.kind.time,
        unit=None if followed is None else registry.units[followed.kind.kind],
        datum=None if followed is None else followed.datum,
        product_class=entry["class"],
        timestep=entry["timestep"],
        first=datetime.combine(first, time()),
        days=days,
        stations=frozenset(features) | {str(station["id"]) for station in stations or ()},
    )


def _per_variable(value: Any, names: Sequence[str] | None) -> list[Any]:
    """Return the distinct values of a recorded fact, stated once or per variable."""
    if isinstance(value, Mapping):
        values = [item for key, item in value.items() if names is None or key in names]
    else:
        values = [value]
    return list(dict.fromkeys(None if item == _NOT_APPLICABLE else item for item in values))


def _facts_of_file(name: str, path: str | Path) -> Facts:
    """Return the facts the record of one file states, reading no values."""
    try:
        with open_file(path) as opened:
            sort, document = opened.sort, opened.record
    except (ProjectionError, ContainerError, OSError) as exc:
        raise ProcessingError(f"product {name!r}: its record cannot be read: {exc}") from exc
    if sort == "result":
        raise ConfigurationError([Problem(name, "it is a result and no product", str(path))])
    if document is None:
        raise ConfigurationError([Problem(name, "the file has no record, so it is no product", str(path))])
    try:
        root = next(item for item in document["@graph"] if item["@id"] == ROOT_ID)
        if not root["conformsTo"]["@id"].startswith(PROFILE_URI + "/"):
            raise ConfigurationError([Problem(name, "its record is not that of a product", str(path))])
        stated = {
            key: json.loads(root[key])
            for key in (
                "quantity_kind",
                "units",
                "datum",
                "time_stamp_position",
                "timestep",
                "timezone",
                "feature_id",
            )
            if key in root
        }
        kinds = stated.get("quantity_kind")
        variables = None
        if isinstance(kinds, Mapping):
            variables = [key for key, value in kinds.items() if value != _NO_KIND] or None

        def one(key: str) -> Any:
            values = _per_variable(stated.get(key), variables)
            if len(values) > 1:
                raise ConfigurationError([Problem(name, f"its variables state several values of {key}", values)])
            return values[0] if values else None

        kind = one("quantity_kind")
        kind = None if kind == _NO_KIND else kind
        position, timestep = one("time_stamp_position"), one("timestep")
        zone = one("timezone")
        if zone != "UTC" and not (isinstance(zone, str) and _OFFSET_CLOCK.match(zone)):
            # The offset of a named zone changes, so its steps have no fixed bounds in UTC.
            raise ConfigurationError([Problem(name, "its time zone is neither UTC nor a UTC offset", zone)])
        stamps = []
        for value in json.loads(root["retrieved_span"])["valid_time"]:
            stamp = pandas.Timestamp(value)
            if stamp.tzinfo is None:
                stamp = stamp.tz_localize("UTC")
            stamps.append(stamp.tz_convert("UTC").tz_localize(None))
        extent = {"valid_time": [stamp.isoformat() for stamp in stamps]}
        days = span_days(extent, position=position, timestep=timestep)
        if days is None or position is None or timestep is None:
            raise ValueError("it states no span, time step or position of its time stamps")
        first = stamps[0].to_pydatetime()
        facts = Facts(
            name=name,
            kind=kind,
            time="instant" if position == "instantaneous" else "period",
            unit=None if kind is None else one("units"),
            datum=one("datum"),
            product_class=json.loads(root["product_class"]),
            timestep=timestep,
            first=first,
            days=days,
            complete=root.get("chain_complete") == "true",
        )
        steps = _steps(facts) if facts.time == "period" else None
        if steps is not None:
            if steps.months:
                month = 1 if steps.months % 12 == 0 else first.month
                first = datetime(first.year, month, 1)
            elif position == "interval_end":
                first -= steps.length
        identifiers = stated.get("feature_id")
        if isinstance(identifiers, str):
            identifiers = [] if identifiers == _NOT_APPLICABLE else [identifiers]
        return replace(facts, first=first, stations=frozenset(map(str, identifiers or ())))
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration) as exc:
        raise ProcessingError(f"product {name!r}: its record cannot be read: {path}: {exc}") from exc


def facts_of_files(name: str, files: Sequence[str | Path]) -> Facts:
    """Return the facts of the finished product `name` from the records of its files.

    A file that is no product is refused with a `ConfigurationError`, and a record that cannot be
    read raises a `ProcessingError`; both name the product.
    """
    if not files:
        raise ConfigurationError([Problem(name, "the product has no file", files)])
    found = [_facts_of_file(name, path) for path in files]
    whole = found[0]
    for other in found[1:]:
        for key in ("kind", "time", "unit", "datum", "product_class", "timestep"):
            if getattr(other, key) != getattr(whole, key):
                values = [getattr(whole, key), getattr(other, key)]
                raise ConfigurationError([Problem(name, f"its files state several values of {key}", values)])
    return replace(
        whole,
        first=min(facts.first for facts in found),
        days=(min(facts.days[0] for facts in found), max(facts.days[1] for facts in found)),
        stations=frozenset().union(*(facts.stations for facts in found)),
        complete=all(facts.complete for facts in found),
    )


# A wanted result of a project.


def _feature_source(label: str, products: Mapping[str, Any]) -> str | None:
    """Return the entry whose feature file names the features of `label`: itself or one it starts from."""
    seen: set[str] = set()
    while label in products and label not in seen:
        if products[label].get("features") is not None:
            return label
        seen.add(label)
        label = products[label].get("input")
    return None


def check_wanted(
    wanted: Any,
    products: Mapping[str, Any],
    *,
    features: Mapping[str, Sequence[str]] | None = None,
    registry: Registry | None = None,
) -> Answer | None:
    """Check one wanted result of a project against its raw product entries.

    `wanted` holds one option of a group of the project file with what the group states once, and
    `features` the names in the feature file of each entry that has one. Without it the names are not
    known yet, so stations and features are not compared in a result that involves them. None means
    that an entry the result names cannot be followed; its own problem is named elsewhere.
    """
    registry = registry or load_registry()
    stated = wanted.alignment
    labels = [label for value in wanted.products.values() for label in ([value] if isinstance(value, str) else value)]
    if stated is not None:
        labels.append(stated.to)
    followed = follow_entries(products, registry=registry)[0]
    if any(label not in followed for label in labels):
        return None
    sources = {label: _feature_source(label, products) for label in labels}
    facts = {
        label: facts_of_entry(
            label,
            products,
            _ANY_DAYS,
            features=() if features is None or source is None else features.get(source, ()),
            registry=registry,
        )
        for label, source in sources.items()
    }
    if features is None and any(sources.values()):
        facts = {label: replace(item, stations=frozenset()) for label, item in facts.items()}
    alignment = None
    if stated is not None:
        alignment = Alignment(
            facts[stated.to],
            stated.method.name,
            stated.reducer.name,
            stated.method.settings,
            stated.reducer.settings,
        )
    return check_result(
        {
            role: facts[value] if isinstance(value, str) else [facts[label] for label in value]
            for role, value in wanted.products.items()
        },
        wanted.option,
        wanted.settings,
        wanted.periods,
        wanted.smallest_share,
        alignment=alignment,
        registry=registry,
    )


# A set of a project.


def check_choices(
    measures: Sequence[tuple[str, Mapping[str, Any]]],
    method: tuple[str, Mapping[str, Any]],
    reducer: tuple[str, Mapping[str, Any]],
    *,
    registry: Registry | None = None,
) -> list[Problem]:
    """Check what a set chooses, each as a name with its settings, without any product.

    A measure is an option for a result with two roles of one product each.
    """
    registry = registry or load_registry()
    problems: list[Problem] = []
    for position, (name, settings) in enumerate(measures):
        where = f"measures.{position}"
        try:
            found = find_option(name, GIVES_RESULT, registry=registry)
            if found is None:
                raise ValueError("the registry holds no such option for a result")
            resolve(*found, dict(settings), registry=registry)
        except ValueError as exc:
            problems.append(Problem(where, str(exc), name))
            continue
        roles = registry.decisions[found[0]].options[found[1]].roles
        if list(roles.values()) != ["one", "one"]:
            problems.append(Problem(where, "a measure takes two roles of one product each", name))
    chosen: list[Problem] = []
    for part, (name, settings) in (("method", method), ("reducer", reducer)):
        _choice(name, settings, part, registry, chosen)
    problems.extend(Problem(item.where.replace("alignment", "matching"), item.message, item.value) for item in chosen)
    return problems


def check_pair(
    baseline: Facts,
    other: Facts,
    stated: Mapping[str, Any],
    *,
    registry: Registry | None = None,
) -> list[Problem]:
    """Check one product beside the baseline of a set, for each measure.

    `stated` is the set as a request states it, so its choices have passed `check_choices`. The
    product is brought to the baseline. One order of the two in the roles of a measure must fit,
    and the problems of the first order are given when neither does.
    """
    registry = registry or load_registry()
    method, reducer = stated["method"], stated["reducer"]
    alignment = Alignment(
        baseline,
        f"{method['decision']}={method['option']}",
        f"{reducer['decision']}={reducer['option']}",
        method["settings"],
        reducer["settings"],
    )
    problems: list[Problem] = []
    for position, measure in enumerate(stated["measures"]):
        first, second = registry.decisions[measure["decision"]].options[measure["option"]].roles
        answers = []
        for one, two in ((first, second), (second, first)):
            answers.append(
                check_result(
                    {one: baseline, two: other},
                    f"{measure['decision']}={measure['option']}",
                    measure["settings"],
                    stated["periods"],
                    stated["share"],
                    alignment=alignment,
                    registry=registry,
                )
            )
            if not answers[-1].problems:
                break
        else:
            problems.extend(
                Problem(
                    f"measures.{position}",
                    f"{other.name} beside {baseline.name}: {item.where}: {item.message}",
                    item.value,
                )
                for item in answers[0].problems
            )
    return problems


def facts_of_request(label: str, entries: Mapping[str, Any], contents: Mapping[str, Any]) -> Facts:
    """Return the facts of the entry `label` from the first part of a request and its contents."""
    entry = entries[label]
    stations: list[Mapping[str, Any]] = []
    features = None
    source, seen = entry, {label}
    while True:
        stations = stations or source["stations"]
        features = features or source.get("features")
        # An entry that starts from another names no dataset, and its main input stands first.
        if any("dataset" in item for item in source["inputs"]):
            break
        name = next((item["label"] for item in source["inputs"] if item["role"] == "input"), None)
        if name is None or name in seen:
            break
        seen.add(name)
        source = entries[name]
    names = [item["name"] for item in contents[features["digest"]]] if features else []
    days = tuple(date.fromisoformat(text) for text in entry["days"]["covered"])
    return Facts(
        name=label,
        kind=entry["kind"]["kind"],
        time=entry["kind"]["time"],
        unit=entry["unit"],
        datum=entry["datum"],
        product_class=entry["class"],
        timestep=entry["timestep"],
        first=datetime.combine(days[0], time()),
        days=days,
        stations=frozenset(names) | {str(station["id"]) for station in stations},
    )


def check_sets(
    request: Request,
    roots: Mapping[str, str | Path],
    *,
    registry: Registry | None = None,
) -> tuple[tuple[str, str], ...]:
    """Check the sets of a request that name a product of another store, by the records of the stores.

    `roots` gives the root of each store a set names. A set that does not fit is refused with a
    `ConfigurationError` that names every problem. An absent product refuses nothing: each is
    returned once, as its store and product.
    """
    # The verdict reads requests, which import this module.
    from hydro_fetch.query.verdict import find_product

    registry = registry or load_registry()
    entries, contents = request.document["products"]["entries"], request.document["contents"]
    problems: list[Problem] = []
    stored: dict[tuple[str, str], Facts | None] = {}
    absent: list[tuple[str, str]] = []

    def read(store: str, product: str, where: str) -> Facts | None:
        key = store, product
        if key not in stored:
            stored[key] = None
            try:
                if store not in roots:
                    raise ConfigurationError([Problem(f"stores.{store}", "no root is given for the store", store)])
                files = find_product(roots[store], product)
                if files is None:
                    absent.append(key)
                else:
                    stored[key] = facts_of_files(f"{product} of store {store}", files)
            except ConfigurationError as error:
                problems.extend(
                    Problem(item.where, f"{item.message} ({where}, product {product} of store {store})", item.value)
                    for item in error.problems
                )
        return stored[key]

    for index, stated in enumerate(request.document["results"]["sets"]):
        yardstick = [] if stated["yardstick"] is None else [stated["yardstick"]]
        references = [stated["baseline"], *stated["variants"], *yardstick]
        # Each product of a store is looked up, so every absent one is named.
        found = [
            facts_of_request(item, entries, contents)
            if isinstance(item, str)
            else read(item["store"], item["product"], f"results.sets.{index}")
            for item in references
        ]
        baseline = found[0]
        if baseline is None:
            continue
        for reference, other in zip(references[1:], found[1:], strict=True):
            # A pair of entries was checked while the project was resolved.
            if other is None or (isinstance(references[0], str) and isinstance(reference, str)):
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", KnownIssueWarning)
                problems.extend(
                    Problem(f"comparisons.{index}.{item.where}", f"set {stated['name']!r}: {item.message}", item.value)
                    for item in check_pair(baseline, other, stated, registry=registry)
                )
    if problems:
        raise ConfigurationError(problems)
    return tuple(absent)
