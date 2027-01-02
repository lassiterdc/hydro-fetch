"""The option registry: resolve a decision or a source selection, or refuse it.

``options.yaml`` lists every registered decision with its options and every registered dataset
with the quantities it provides. A selection is checked here, before anything is retrieved.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import cache
from importlib import import_module, metadata
from numbers import Integral, Real
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from shapely.geometry import shape as geojson_shape

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.markers import promotable
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.profile import IMPORT_PATH_PATTERN, RELATIONS

__all__ = [
    "CLOSING_FILES",
    "DATUM_NONE",
    "FEATURE_CELLS",
    "GIVES",
    "GIVES_PRODUCT",
    "GIVES_RESULT",
    "KINDS",
    "LIBRARIES",
    "ROLE_COUNTS",
    "TIMES",
    "VERTICAL_DATUM",
    "WHOLE_PERIODS",
    "Dataset",
    "Decision",
    "Features",
    "Kind",
    "KindRow",
    "KnownIssueWarning",
    "Margin",
    "Option",
    "OptionRefused",
    "Quantity",
    "Registry",
    "RegistryError",
    "ResultGrid",
    "Setting",
    "Shared",
    "ValueVersionWarning",
    "check_products",
    "check_role_counts",
    "current_value_versions",
    "days_read",
    "follow_kind",
    "implementation",
    "known_issue_report",
    "load_registry",
    "margin_cells",
    "margin_days",
    "resolve",
    "resolve_source",
]

REGISTRY_PATH = Path(__file__).with_name("options.yaml")

SUPPORTED = "supported"
STATES = (SUPPORTED, "enabled_future", "blocked", "ruled_out")
# The one key that a state requires beside `state`, saying why the option is not available.
STATE_NOTES = {"blocked": "interface_change", "ruled_out": "reason"}
SELECTION_REQUIRED = "selection_required"
NAMED_DEFAULT = "named_default"
POLICIES = (SELECTION_REQUIRED, NAMED_DEFAULT)
SETTING_TYPES = ("float", "int", "str", "bool")
DEPENDENCE = ("independent", "dependent")
DEPENDENCE_ARMS = ("temporal", "spatial")
KINDS = ("rate", "amount", "level")
TIMES = ("instant", "period")
CLOSING_FILES = ("same_day", "next_day")
WHOLE_PERIODS = ("P1M", "P1Y")
RESULT_GRID = ("none", "unknown")
GRID_KEYS = ("crs", "x", "y", "nx", "ny")
GIVES = ("product", "result")
GIVES_PRODUCT = "product"
GIVES_RESULT = "result"
# How many products a role of a result option takes.
ROLE_COUNTS = ("one", "at_most_one", "one_or_more", "any_number")
VERTICAL_DATUM = ("accepted", "refused")
FEATURE_CELLS = ("holds_point", "shares_ground")
# The value of a role's `accepts` that is matched against no kind, and the datum `none`.
ANY_ROLE = "any"
DATUM_NONE = "none"
# The numerical libraries whose versions the shared value version holds for.
LIBRARIES = (
    "numpy",
    "xarray",
    "zarr",
    "netcdf4",
    "shapely",
    "rioxarray",
    "rasterio",
    "pandas",
    "pint",
    "geopandas",
    "eccodes",
    "eccodeslib",
    "pyproj",
)
# The role entry that applies to the single input of a step that names no role itself.
INPUT_ROLE = "input"
SOURCE_ROLE = "source"


class RegistryError(ValueError):
    """A registry file or one of its entries is missing, malformed or contradictory."""


class OptionRefused(ValueError):  # noqa: N818
    """A selection the registry does not allow; `decision` and `value` hold what was received."""

    def __init__(self, decision: Any, value: Any, reason: str) -> None:
        super().__init__(f"decision {decision!r}: {reason}; received {value!r}")
        self.decision = decision
        self.value = value


class KnownIssueWarning(UserWarning):
    """The selected option has a known issue."""


class ValueVersionWarning(UserWarning):
    """A running numerical library version is not held by the shared value version."""


# Show the warning on every resolve, not once per call site; a caller's own filters still win.
warnings.simplefilter("always", KnownIssueWarning, append=True)
warnings.simplefilter("always", ValueVersionWarning, append=True)


@dataclass(frozen=True)
class Setting:
    """One numeric or named setting of an option.

    A contested setting has no default and lists its contending `values` or `bounds`. A supplied
    one is a text that the request fills in; it has neither and may be left out. Any other one is
    settled and has a `default` and the `ground` for it.
    """

    type: str
    contested: bool
    text: str
    default: Any = None
    ground: str | None = None
    values: tuple[Any, ...] = ()
    bounds: tuple[Any, ...] = ()
    relation: str = "exact"
    supplied: bool = False


@dataclass(frozen=True)
class Features:
    """What an option that takes features needs of them.

    `cells` is ``holds_point`` (the one cell that holds the point of a feature) or
    ``shares_ground`` (every cell that shares ground with it). `setting` names the supplied
    setting of the option.
    """

    cells: str
    setting: str


@dataclass(frozen=True)
class Kind:
    """The kind of a quantity, its time, and its datum.

    `time` says whether the values are at an instant or over a period, and `datum` whether they
    carry a vertical datum.
    """

    kind: str
    time: str
    datum: bool = False


@dataclass(frozen=True)
class Margin:
    """How much an option reads around a result for one input role.

    `cells` is a whole number or the name of an integer setting of the option. Exactly one of the
    two numbers of days and `whole_period` is stated; each may be the name of a setting.
    """

    cells: int | str
    days_before: int | str | None = None
    days_after: int | str | None = None
    whole_period: str | None = None


@dataclass(frozen=True)
class ResultGrid:
    """The grid an option's result keeps.

    `kind` is ``input`` (the grid of the input in `role`), ``grid`` (the grid written out),
    ``none`` (a result on no grid) or ``unknown`` (not known before retrieval).
    """

    kind: str
    role: str | None = None
    grid: Grid | None = None


@dataclass(frozen=True)
class KindRow:
    """One combination of input facts an option accepts, and the facts it gives for them.

    A row of an option for a product gives a kind, and every role states one. A row of an option
    for a result gives none, and a role may state `any`, held here as None.
    """

    accepts: Mapping[str, Kind | None]
    gives: Kind | None = None


@dataclass(frozen=True)
class Option:
    """One option of a decision; only a supported option can be selected.

    A supported option states whether it gives a `product` or a `result` and the value version of
    its values. A product option states its margins, result grid and kinds, and the input role its
    level takes its datum from when a row gives a level. A result option states its roles, its
    rows of kinds and whether a vertical datum is accepted.
    """

    state: str
    implementation: str | None
    window_dependence: Mapping[str, str]
    settings: Mapping[str, Setting]
    known_issues: tuple[str, ...]
    text: str
    note: str | None = None
    gives: str | None = None
    value_version: str | None = None
    margins: Mapping[str, Margin] = field(default_factory=lambda: MappingProxyType({}))
    result_grid: ResultGrid | None = None
    kinds: tuple[KindRow, ...] = ()
    roles: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    vertical_datum: str | None = None
    datum_from: str | None = None
    features: Features | None = None


@dataclass(frozen=True)
class Decision:
    """One methodological decision; `default` is None when a selection is required."""

    owner: str
    policy: str
    default: str | None
    ground: str | None
    options: Mapping[str, Option]
    text: str


@dataclass(frozen=True)
class Quantity:
    """The facts of one quantity; a dataset that is not supported may leave them out.

    `closing_file` is stated only for a quantity over a period: the source file that holds the last
    period of a UTC day.
    """

    kind: str | None = None
    time: str | None = None
    closing_file: str | None = None


@dataclass(frozen=True)
class Dataset:
    """One dataset: the quantities it can supply, its shape, how its data arose and its state.

    A supported dataset states its archive `version`, its `first_day`, its `grid` (None for a
    dataset of stations) and its `full_domain`, which the loader makes from the grid when the
    dataset states one. Its `quantities` maps each quantity to its facts.
    """

    state: str
    quantities: Mapping[str, Quantity]
    classes: tuple[str, ...]
    axes: tuple[str, ...]
    arose: str
    text: str
    library: str | None = None
    note: str | None = None
    version: str | None = None
    first_day: date | None = None
    grid: Grid | None = None
    full_domain: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Shared:
    """The value version of the code all products share and the versions it holds for.

    `libraries` maps each numerical library to the versions that hold the label.
    """

    value_version: str
    libraries: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class Registry:
    """The validated registry of decisions, datasets, shared value versions and units."""

    decisions: Mapping[str, Decision]
    datasets: Mapping[str, Dataset]
    shared: Shared
    units: Mapping[str, str]


# Loading.


def _mapping(value: Any, entry: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) and key for key in value):
        raise RegistryError(f"{entry}: expected a mapping with names as keys")
    return value


def _keys(body: Mapping[str, Any], required: Sequence[str], optional: Sequence[str], entry: str) -> None:
    missing = [key for key in required if key not in body]
    if missing:
        raise RegistryError(f"{entry}: missing {', '.join(missing)}")
    extra = sorted(key for key in body if key not in required and key not in optional)
    if extra:
        raise RegistryError(f"{entry}: unknown key(s) {', '.join(extra)}")


def _member(value: Any, allowed: tuple[str, ...], label: str, entry: str) -> str:
    if value not in allowed:
        raise RegistryError(f"{entry}: unknown {label} {value!r}; expected one of {', '.join(allowed)}")
    return value


def _text(value: Any, label: str, entry: str) -> str:
    if not isinstance(value, str) or not value:
        raise RegistryError(f"{entry}: {label} must be a non-empty string")
    return value


def _texts(value: Any, label: str, entry: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise RegistryError(f"{entry}: {label} must be a non-empty list")
    return tuple(_text(item, label, entry) for item in value)


def _day(value: Any, label: str, entry: str) -> date:
    """Return a date from an unquoted date or a quoted ISO date text."""
    if isinstance(value, datetime):
        raise RegistryError(f"{entry}: {label} {value!r} is not a date")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise RegistryError(f"{entry}: {label} {value!r} is not a date") from exc
    raise RegistryError(f"{entry}: {label} {value!r} is not a date")


def _convert(value: Any, type_name: str) -> Any:
    """Return `value` as the declared type, so that equal values give one identity."""
    if type_name == "bool" and isinstance(value, bool):
        return value
    if type_name == "str" and isinstance(value, str):
        return str(value)
    if isinstance(value, Real) and not isinstance(value, bool):
        if type_name == "int":
            if isinstance(value, Integral):
                return int(value)
            if float(value).is_integer():
                return int(float(value))
        if type_name == "float":
            try:
                number = float(value)
            except OverflowError:
                number = math.inf
            if math.isfinite(number):
                return number + 0.0  # -0.0 and 0.0 are one value
    raise ValueError(f"not a {type_name}")


def _declared(value: Any, type_name: str, entry: str) -> Any:
    try:
        return _convert(value, type_name)
    except ValueError as exc:
        raise RegistryError(f"{entry}: {value!r} is {exc}") from exc


def _parse_setting(raw: Any, entry: str) -> Setting:
    body = _mapping(raw, entry)
    contested = "contested" in body
    supplied = "supplied" in body
    if supplied:
        _keys(body, ("type", "text", "supplied"), ("relation",), entry)
    else:
        required = ("type", "text", "contested") if contested else ("type", "text", "default", "ground")
        _keys(body, required, ("relation",), entry)
    type_name = _member(body["type"], SETTING_TYPES, "type", entry)
    relation = _member(body.get("relation", "exact"), RELATIONS, "relation", entry)
    text = _text(body["text"], "text", entry)
    if supplied:
        if body["supplied"] is not True or type_name != "str":
            raise RegistryError(f"{entry}: a supplied setting is stated as type str with supplied true")
        return Setting(type=type_name, contested=False, text=text, relation=relation, supplied=True)
    if not contested:
        return Setting(
            type=type_name,
            contested=False,
            text=text,
            default=_declared(body["default"], type_name, entry),
            ground=_text(body["ground"], "ground", entry),
            relation=relation,
        )
    spread = _mapping(body["contested"], f"{entry}.contested")
    if set(spread) not in ({"values"}, {"range"}):
        raise RegistryError(f"{entry}.contested: give either values or range")
    ((kind, items),) = spread.items()
    if not isinstance(items, list) or not items:
        raise RegistryError(f"{entry}.contested: {kind} must be a non-empty list")
    converted = tuple(_declared(item, type_name, f"{entry}.contested") for item in items)
    if kind == "values":
        return Setting(type=type_name, contested=True, text=text, values=converted, relation=relation)
    if type_name not in ("float", "int") or len(converted) != 2 or converted[0] > converted[1]:
        raise RegistryError(f"{entry}.contested: range must be two numbers, low then high")
    return Setting(type=type_name, contested=True, text=text, bounds=converted, relation=relation)


def _parse_quantity(raw: Any, supported: bool, entry: str) -> Quantity:
    names = {"kind": KINDS, "time": TIMES, "closing_file": CLOSING_FILES}
    body = _mapping({} if raw is None and not supported else raw, entry)
    _keys(body, ("kind", "time") if supported else (), tuple(names), entry)
    facts = Quantity(**{name: _member(value, names[name], name, entry) for name, value in body.items()})
    if facts.kind == "amount" and facts.time == "instant":
        raise RegistryError(f"{entry}: an amount falls in a period and cannot be at an instant")
    if facts.time == "instant" and facts.closing_file:
        raise RegistryError(f"{entry}: closing_file is stated only for a quantity over a period")
    if supported and facts.time == "period" and not facts.closing_file:
        raise RegistryError(f"{entry}: missing closing_file")
    return facts


def _parse_kind_fact(raw: Any, entry: str) -> Kind:
    body = _mapping(raw, entry)
    _keys(body, ("kind", "time"), (), entry)
    facts = _parse_quantity(body, False, entry)
    return Kind(facts.kind, facts.time)


def _parse_kinds(raw: Any, roles: set[str], entry: str) -> tuple[KindRow, ...]:
    if not isinstance(raw, list) or not raw:
        raise RegistryError(f"{entry}: kinds must be a non-empty list of rows")
    rows: list[KindRow] = []
    seen: dict[tuple[tuple[str, str, str], ...], int] = {}
    for position, item in enumerate(raw):
        row_entry = f"{entry}.kinds[{position}]"
        body = _mapping(item, row_entry)
        _keys(body, ("accepts", "gives"), (), row_entry)
        accepts_raw = _mapping(body["accepts"], f"{row_entry}.accepts")
        if set(accepts_raw) != roles:
            raise RegistryError(f"{row_entry}: accepts must name the roles margins lists: {sorted(roles)}")
        accepts = {role: _parse_kind_fact(value, f"{row_entry}.accepts.{role}") for role, value in accepts_raw.items()}
        gives = _parse_kind_fact(body["gives"], f"{row_entry}.gives")
        signature = tuple(sorted((role, fact.kind, fact.time) for role, fact in accepts.items()))
        if signature in seen:
            raise RegistryError(f"{row_entry}: accepts the same facts as row {seen[signature]}")
        seen[signature] = position
        rows.append(KindRow(MappingProxyType(accepts), gives))
    return tuple(rows)


def _parse_roles(raw: Any, entry: str) -> Mapping[str, str]:
    body = _mapping(raw, f"{entry}.roles")
    if not body:
        raise RegistryError(f"{entry}.roles: must give at least one role")
    return MappingProxyType(
        {
            role: _member(value, ROLE_COUNTS, "number of products", f"{entry}.roles.{role}")
            for role, value in body.items()
        }
    )


def _parse_result_kinds(raw: Any, roles: set[str], entry: str) -> tuple[KindRow, ...]:
    if not isinstance(raw, list) or not raw:
        raise RegistryError(f"{entry}: kinds must be a non-empty list of rows")
    rows: list[KindRow] = []
    seen: dict[tuple[tuple[str, tuple[str, ...]], ...], int] = {}
    for position, item in enumerate(raw):
        row_entry = f"{entry}.kinds[{position}]"
        body = _mapping(item, row_entry)
        _keys(body, ("accepts",), (), row_entry)
        accepts_raw = _mapping(body["accepts"], f"{row_entry}.accepts")
        if set(accepts_raw) != roles:
            raise RegistryError(f"{row_entry}: accepts must name the roles roles lists: {sorted(roles)}")
        accepts: dict[str, Kind | None] = {}
        for role, value in accepts_raw.items():
            if value == ANY_ROLE:
                accepts[role] = None
            else:
                accepts[role] = _parse_kind_fact(value, f"{row_entry}.accepts.{role}")
        signature = tuple(
            sorted((role, ("any",) if fact is None else (fact.kind, fact.time)) for role, fact in accepts.items())
        )
        if signature in seen:
            raise RegistryError(f"{row_entry}: accepts the same facts as row {seen[signature]}")
        seen[signature] = position
        rows.append(KindRow(MappingProxyType(accepts)))
    return tuple(rows)


def _parse_margin_number(value: Any, settings: Mapping[str, Setting], label: str, entry: str) -> int | str:
    if isinstance(value, bool):
        raise RegistryError(f"{entry}.{label}: {value!r} is not a whole number of zero or more")
    if isinstance(value, Integral):
        if value < 0:
            raise RegistryError(f"{entry}.{label}: {value!r} is negative")
        return int(value)
    if isinstance(value, str):
        setting = settings.get(value)
        if setting is None:
            raise RegistryError(f"{entry}.{label}: {value!r} names no declared setting")
        if setting.type != "int":
            raise RegistryError(f"{entry}.{label}: setting {value!r} is not an integer setting")
        if not setting.contested and isinstance(setting.default, Real) and setting.default < 0:
            raise RegistryError(f"{entry}.{label}: setting {value!r} has a negative default")
        return value
    raise RegistryError(f"{entry}.{label}: {value!r} is not a whole number of zero or more")


def _parse_whole_period(value: Any, settings: Mapping[str, Setting], entry: str) -> str:
    if not isinstance(value, str) or not value:
        raise RegistryError(f"{entry}.whole_period: {value!r} is not a whole period")
    if value in WHOLE_PERIODS:
        return value
    setting = settings.get(value)
    if setting is None:
        raise RegistryError(f"{entry}.whole_period: {value!r} names no declared setting")
    if setting.type != "str":
        raise RegistryError(f"{entry}.whole_period: setting {value!r} is not a text setting")
    return value


def _parse_margin(raw: Any, settings: Mapping[str, Setting], entry: str) -> Margin:
    body = _mapping(raw, entry)
    if "whole_period" in body:
        _keys(body, ("cells", "whole_period"), (), entry)
        cells = _parse_margin_number(body["cells"], settings, "cells", entry)
        period = _parse_whole_period(body["whole_period"], settings, entry)
        return Margin(cells=cells, whole_period=period)
    _keys(body, ("cells", "days_before", "days_after"), (), entry)
    cells = _parse_margin_number(body["cells"], settings, "cells", entry)
    before = _parse_margin_number(body["days_before"], settings, "days_before", entry)
    after = _parse_margin_number(body["days_after"], settings, "days_after", entry)
    return Margin(cells=cells, days_before=before, days_after=after)


def _parse_margins(raw: Any, settings: Mapping[str, Setting], entry: str) -> Mapping[str, Margin]:
    body = _mapping(raw, entry)
    if not body:
        raise RegistryError(f"{entry}: must give a margin for at least one role")
    return MappingProxyType({role: _parse_margin(value, settings, f"{entry}.{role}") for role, value in body.items()})


def _parse_result_grid(raw: Any, roles: set[str], entry: str) -> ResultGrid:
    if isinstance(raw, str):
        if raw in RESULT_GRID:
            return ResultGrid(raw)
        raise RegistryError(f"{entry}: unknown result grid {raw!r}; expected input, grid, none or unknown")
    body = _mapping(raw, entry)
    if set(body) == {"input"}:
        role = _text(body["input"], "role", entry)
        if role not in roles:
            raise RegistryError(f"{entry}: role {role!r} is not a role that margins lists")
        return ResultGrid("input", role=role)
    if set(body) == {"grid"}:
        return ResultGrid("grid", grid=_parse_grid(body["grid"], f"{entry}.grid"))
    raise RegistryError(f"{entry}: result grid must be {{input: role}}, {{grid: ...}}, none or unknown")


def _parse_option(raw: Any, entry: str) -> Option:
    body = _mapping(raw, entry)
    state = _member(body.get("state"), STATES, "state", entry)
    if state != SUPPORTED:
        note = STATE_NOTES.get(state)
        _keys(body, ("state", "text", note) if note else ("state", "text"), (), entry)
        return Option(
            state=state,
            implementation=None,
            window_dependence=MappingProxyType({}),
            settings=MappingProxyType({}),
            known_issues=(),
            text=_text(body["text"], "text", entry),
            note=_text(body[note], note, entry) if note else None,
        )
    if "gives" not in body:
        raise RegistryError(f"{entry}: missing gives")
    gives = _member(body["gives"], GIVES, "gives", entry)
    if gives == GIVES_RESULT:
        return _parse_result_option(body, entry, state, gives)
    return _parse_product_option(body, entry, state, gives)


def _parse_settings(body: Mapping[str, Any], entry: str) -> Mapping[str, Setting]:
    return MappingProxyType(
        {
            name: _parse_setting(value, f"{entry}.settings.{name}")
            for name, value in _mapping(body.get("settings", {}), f"{entry}.settings").items()
        }
    )


def _parse_features(raw: Any, settings: Mapping[str, Setting], entry: str) -> Features:
    body = _mapping(raw, entry)
    _keys(body, ("cells", "setting"), (), entry)
    cells = _member(body["cells"], FEATURE_CELLS, "cells", entry)
    name = _text(body["setting"], "setting", entry)
    setting = settings.get(name)
    if setting is None or not setting.supplied:
        raise RegistryError(f"{entry}.setting: {name!r} is not a supplied setting of the option")
    return Features(cells, name)


def _parse_product_option(body: Mapping[str, Any], entry: str, state: str, gives: str) -> Option:
    _keys(
        body,
        (
            "state",
            "text",
            "gives",
            "implementation",
            "value_version",
            "window_dependence",
            "margins",
            "result_grid",
            "kinds",
        ),
        ("settings", "known_issues", "datum_from", "features"),
        entry,
    )
    path = _text(body["implementation"], "implementation", entry)
    if not IMPORT_PATH_PATTERN.match(path):
        raise RegistryError(f"{entry}: implementation {path!r} is not module:attribute")
    value_version = _text(body["value_version"], "value_version", entry)
    dependence = _mapping(body["window_dependence"], f"{entry}.window_dependence")
    _keys(dependence, DEPENDENCE_ARMS, (), f"{entry}.window_dependence")
    for arm, value in dependence.items():
        _member(value, DEPENDENCE, f"{arm} dependence", f"{entry}.window_dependence")
    settings = _parse_settings(body, entry)
    margins = _parse_margins(body["margins"], settings, f"{entry}.margins")
    roles = set(margins)
    result_grid = _parse_result_grid(body["result_grid"], roles, f"{entry}.result_grid")
    kinds = _parse_kinds(body["kinds"], roles, entry)
    datum_from = _parse_datum_from(body, entry, roles, kinds)
    issues = body.get("known_issues", [])
    return Option(
        state=state,
        implementation=path,
        window_dependence=MappingProxyType(dict(dependence)),
        settings=settings,
        known_issues=_texts(issues, "known_issues", entry) if issues != [] else (),
        text=_text(body["text"], "text", entry),
        gives=gives,
        value_version=value_version,
        margins=margins,
        result_grid=result_grid,
        kinds=kinds,
        datum_from=datum_from,
        features=_parse_features(body["features"], settings, f"{entry}.features") if "features" in body else None,
    )


def _parse_datum_from(body: Mapping[str, Any], entry: str, roles: set[str], kinds: Sequence[KindRow]) -> str | None:
    gives_level = any(row.gives is not None and row.gives.kind == "level" for row in kinds)
    if not gives_level:
        if "datum_from" in body:
            raise RegistryError(f"{entry}: datum_from is stated on an option that gives no level")
        return None
    if "datum_from" not in body:
        raise RegistryError(f"{entry}: missing datum_from")
    datum_from = _text(body["datum_from"], "datum_from", entry)
    if datum_from != DATUM_NONE and datum_from not in roles:
        raise RegistryError(f"{entry}.datum_from: {datum_from!r} is not a role the option takes")
    return datum_from


def _parse_result_option(body: Mapping[str, Any], entry: str, state: str, gives: str) -> Option:
    _keys(
        body,
        ("state", "text", "gives", "implementation", "value_version", "roles", "kinds"),
        ("settings", "known_issues", "vertical_datum"),
        entry,
    )
    path = _text(body["implementation"], "implementation", entry)
    if not IMPORT_PATH_PATTERN.match(path):
        raise RegistryError(f"{entry}: implementation {path!r} is not module:attribute")
    value_version = _text(body["value_version"], "value_version", entry)
    roles = _parse_roles(body["roles"], entry)
    kinds = _parse_result_kinds(body["kinds"], set(roles), entry)
    checked = {role for role in roles if not all(row.accepts[role] is None for row in kinds)}
    if "vertical_datum" in body:
        if not checked:
            raise RegistryError(f"{entry}: vertical_datum is refused when every role states any")
        vertical_datum = _member(body["vertical_datum"], VERTICAL_DATUM, "vertical_datum", entry)
    elif checked:
        raise RegistryError(f"{entry}: missing vertical_datum")
    else:
        vertical_datum = None
    issues = body.get("known_issues", [])
    return Option(
        state=state,
        implementation=path,
        window_dependence=MappingProxyType({}),
        settings=_parse_settings(body, entry),
        known_issues=_texts(issues, "known_issues", entry) if issues != [] else (),
        text=_text(body["text"], "text", entry),
        gives=gives,
        value_version=value_version,
        kinds=kinds,
        roles=roles,
        vertical_datum=vertical_datum,
    )


def _parse_decision(raw: Any, entry: str) -> Decision:
    body = _mapping(raw, entry)
    policy = _member(body.get("policy"), POLICIES, "policy", entry)
    named = ("default", "ground") if policy == NAMED_DEFAULT else ()
    _keys(body, ("text", "owner", "policy", "options", *named), (), entry)
    options = {
        name: _parse_option(value, f"{entry}.options.{name}")
        for name, value in _mapping(body["options"], f"{entry}.options").items()
    }
    if not options:
        raise RegistryError(f"{entry}: lists no option")
    default = ground = None
    if named:
        default = _text(body["default"], "default", entry)
        ground = _text(body["ground"], "ground", entry)
        if default not in options or options[default].state == "ruled_out":
            raise RegistryError(f"{entry}: default {default!r} is not a listed option that can be selected")
    return Decision(
        owner=_text(body["owner"], "owner", entry),
        policy=policy,
        default=default,
        ground=ground,
        options=MappingProxyType(options),
        text=_text(body["text"], "text", entry),
    )


def _parse_grid(raw: Any, entry: str) -> Grid:
    if not isinstance(raw, Mapping):
        raise RegistryError(f"{entry}: expected a mapping with the keys crs, x, y, nx and ny")
    missing = [key for key in GRID_KEYS if key not in raw]
    if missing:
        raise RegistryError(f"{entry}: missing {', '.join(missing)}")
    extra = sorted(key for key in raw if key not in GRID_KEYS)
    if extra:
        raise RegistryError(f"{entry}: unknown key(s) {', '.join(extra)}")
    try:
        return Grid(raw["crs"], raw["x"], raw["y"], raw["nx"], raw["ny"])
    except ConfigurationError as exc:
        raise RegistryError(f"{entry}: {exc}") from exc


def _parse_dataset_grid(raw: Any, entry: str) -> Grid | None:
    if isinstance(raw, str):
        if raw == "none":
            return None
        raise RegistryError(f"{entry}: unknown grid {raw!r}; give a grid or none")
    return _parse_grid(raw, entry)


def _parse_area(raw: Any, entry: str) -> Mapping[str, Any]:
    body = _mapping(raw, entry)
    _keys(body, ("crs", "geometry"), (), entry)
    crs = _text(body["crs"], "crs", entry)
    geometry = body["geometry"]
    if not isinstance(geometry, Mapping):
        raise RegistryError(f"{entry}: geometry must be a GeoJSON mapping")
    try:
        geojson_shape(dict(geometry))
    except Exception as exc:  # shapely raises several error types for malformed geometry
        raise RegistryError(f"{entry}: geometry cannot be read: {exc}") from exc
    return {"crs": crs, "geometry": dict(geometry)}


def _parse_dataset(raw: Any, entry: str) -> Dataset:
    body = _mapping(raw, entry)
    state = _member(body.get("state"), STATES, "state", entry)
    note = STATE_NOTES.get(state)
    supported = state == SUPPORTED
    facts = ("version", "first_day", "grid")
    required = ("state", "text", "quantities", "classes", "axes", "arose", *((note,) if note else ()))
    if supported:
        _keys(body, (*required, *facts), ("library", "full_domain"), entry)
    else:
        _keys(body, required, ("library", *facts, "full_domain"), entry)
    quantities = body["quantities"]
    if not supported and isinstance(quantities, list):
        quantities = dict.fromkeys(_texts(quantities, "quantities", entry))  # names with no facts
    quantities = _mapping(quantities, f"{entry}.quantities")
    if not quantities:
        raise RegistryError(f"{entry}: quantities must not be empty")
    version = _text(body["version"], "version", entry) if "version" in body else None
    first_day = _day(body["first_day"], "first_day", entry) if "first_day" in body else None
    grid = _parse_dataset_grid(body["grid"], f"{entry}.grid") if "grid" in body else None
    if supported and grid is None and "full_domain" not in body:
        raise RegistryError(f"{entry}: a dataset without a grid must state full_domain")
    if supported and grid is not None and "full_domain" in body:
        raise RegistryError(f"{entry}: a dataset with a grid must not state full_domain")
    domain: Mapping[str, Any] | None = None
    if "full_domain" in body:
        domain = _parse_area(body["full_domain"], f"{entry}.full_domain")
    elif grid is not None:
        domain = grid.area()
    return Dataset(
        state=state,
        quantities=MappingProxyType(
            {
                name: _parse_quantity(value, supported, f"{entry}.quantities.{name}")
                for name, value in quantities.items()
            }
        ),
        classes=_texts(body["classes"], "classes", entry),
        axes=_texts(body["axes"], "axes", entry),
        arose=_text(body["arose"], "arose", entry),
        text=_text(body["text"], "text", entry),
        library=_text(body["library"], "library", entry) if "library" in body else None,
        note=_text(body[note], note, entry) if note else None,
        version=version,
        first_day=first_day,
        grid=grid,
        full_domain=domain,
    )


def _parse_shared(raw: Any, entry: str) -> Shared:
    body = _mapping(raw, entry)
    _keys(body, ("value_version", "libraries"), (), entry)
    value_version = _text(body["value_version"], "value_version", entry)
    libraries_raw = _mapping(body["libraries"], f"{entry}.libraries")
    missing = [name for name in LIBRARIES if name not in libraries_raw]
    if missing:
        raise RegistryError(f"{entry}.libraries: missing {', '.join(missing)}")
    extra = sorted(name for name in libraries_raw if name not in LIBRARIES)
    if extra:
        raise RegistryError(f"{entry}.libraries: unknown library(ies) {', '.join(extra)}")
    libraries = {name: _texts(libraries_raw[name], name, f"{entry}.libraries") for name in LIBRARIES}
    return Shared(value_version, MappingProxyType(libraries))


def _parse_units(raw: Any, entry: str) -> Mapping[str, str]:
    body = _mapping(raw, entry)
    _keys(body, KINDS, (), entry)
    return MappingProxyType({kind: _text(body[kind], kind, entry) for kind in KINDS})


@cache
def _load_cached(path_text: str) -> Registry:
    path = Path(path_text)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RegistryError(f"registry {path}: cannot read: {exc}") from exc
    body = _mapping(raw, "registry")
    _keys(body, ("decisions", "datasets", "shared", "units"), (), "registry")
    return Registry(
        decisions=MappingProxyType(
            {
                name: _parse_decision(value, f"decisions.{name}")
                for name, value in _mapping(body["decisions"], "decisions").items()
            }
        ),
        datasets=MappingProxyType(
            {
                name: _parse_dataset(value, f"datasets.{name}")
                for name, value in _mapping(body["datasets"], "datasets").items()
            }
        ),
        shared=_parse_shared(body["shared"], "registry.shared"),
        units=_parse_units(body["units"], "registry.units"),
    )


def load_registry(path: str | Path | None = None) -> Registry:
    """Load and validate a registry file once per process; the default is ``options.yaml``."""
    return _load_cached(str(REGISTRY_PATH if path is None else Path(path).resolve()))


# Resolution.


def _supported_option(registry: Registry, decision: str, selection: Any) -> tuple[str, Option]:
    """Return the name and entry of the supported option that `selection` picks for `decision`."""
    found = registry.decisions.get(decision) if isinstance(decision, str) else None
    if found is None:
        raise OptionRefused(decision, selection, "unknown decision")
    name = found.default if selection is None else selection
    if name is None:
        raise OptionRefused(decision, selection, "a selection is required")
    option = found.options.get(name) if isinstance(name, str) else None
    if option is None:
        raise OptionRefused(decision, name, "unregistered option")
    if option.state != SUPPORTED:
        raise OptionRefused(decision, name, f"unsupported option (state {option.state})")
    return name, option


def _resolve_settings(decision: str, declared: Mapping[str, Setting], received: Any) -> dict[str, Any]:
    """Return every declared setting of an option with its value converted to the declared type.

    A supplied setting that is not given is left out.
    """
    given = {} if received is None else received
    if not isinstance(given, Mapping):
        raise OptionRefused(decision, received, "settings must be a mapping")
    for name, value in given.items():
        if name not in declared:
            raise OptionRefused(decision, value, f"unknown setting {name!r}")
    out = {}
    for name, setting in declared.items():
        if name not in given:
            if setting.contested:
                raise OptionRefused(decision, received, f"contested setting {name!r} is missing")
            if not setting.supplied:
                out[name] = setting.default
            continue
        try:
            out[name] = _convert(given[name], setting.type)
        except ValueError as exc:
            raise OptionRefused(decision, given[name], f"setting {name!r} is {exc}") from exc
    return out


def _margin_setting_names(option: Option) -> set[str]:
    """Return the names of the settings that a margin of `option` names."""
    names: set[str] = set()
    for margin in option.margins.values():
        for value in (margin.cells, margin.days_before, margin.days_after):
            if isinstance(value, str):
                names.add(value)
        if isinstance(margin.whole_period, str) and margin.whole_period not in WHOLE_PERIODS:
            names.add(margin.whole_period)
    return names


def _refuse_negative_margins(decision: str, name: str, option: Option, settings: Mapping[str, Any]) -> None:
    for setting in sorted(_margin_setting_names(option)):
        declared = option.settings.get(setting)
        value = settings.get(setting)
        if declared is None or declared.type not in ("int", "float") or isinstance(value, bool):
            continue
        if isinstance(value, Real) and value < 0:
            raise OptionRefused(
                decision,
                value,
                f"option {name!r}: setting {setting!r} named by a margin is negative",
            )


@promotable("shared.option_resolver")
def resolve(
    decision: str,
    selection: str | None = None,
    settings: Mapping[str, Any] | None = None,
    *,
    registry: Registry | None = None,
) -> MethodStep:
    """Return the step for `selection`, with every setting of the option, or raise OptionRefused.

    The step names no inputs and no produced variables; the code that runs it adds them.
    """
    name, option = _supported_option(registry or load_registry(), decision, selection)
    resolved = _resolve_settings(decision, option.settings, settings)
    _refuse_negative_margins(decision, name, option, resolved)
    step = MethodStep(decision, name, resolved)
    for issue in option.known_issues:
        warnings.warn(f"{decision}={name}: {issue}", KnownIssueWarning, stacklevel=2)
    return step


def implementation(step: MethodStep, *, registry: Registry | None = None) -> Callable[..., Any]:
    """Import and return the function that the step's registry entry names."""
    _, option = _supported_option(registry or load_registry(), step.decision, step.option)
    module, attribute = option.implementation.split(":")
    try:
        return getattr(import_module(module), attribute)
    except (ImportError, AttributeError) as exc:
        raise RegistryError(f"{step.decision}={step.option}: cannot import {option.implementation}: {exc}") from exc


def _as_kind(value: Any, decision: str, received: Any) -> Kind:
    if isinstance(value, Kind):
        return value
    if isinstance(value, Quantity):
        value = {"kind": value.kind, "time": value.time}
    if (
        isinstance(value, Mapping)
        and "kind" in value
        and "time" in value
        and value["kind"] in KINDS
        and value["time"] in TIMES
    ):
        datum = value.get("datum", False)
        if not isinstance(datum, bool):
            raise OptionRefused(decision, received, "whether a product has a datum is given as true or false")
        return Kind(value["kind"], value["time"], datum)
    raise OptionRefused(decision, received, "an input must give a kind and instant or period")


def _accepts_kind(accept: Kind | None, fact: Kind) -> bool:
    """Whether a row's entry for a role accepts the kind and instant or period of `fact`."""
    return accept is not None and (accept.kind, accept.time) == (fact.kind, fact.time)


def _fact_text(fact: Kind) -> str:
    return f"{fact.kind} at {fact.time}" + (" with a datum" if fact.datum else "")


def _input_facts(decision: str, inputs: Any) -> dict[str, list[Kind]]:
    """Return the facts of each input role, accepting a fact or a list of facts for a role."""
    if not isinstance(inputs, Mapping):
        raise OptionRefused(decision, inputs, "inputs must be a mapping by role")
    out: dict[str, list[Kind]] = {}
    for role, value in inputs.items():
        if not isinstance(role, str) or not role:
            raise OptionRefused(decision, inputs, "input roles must be names")
        values = list(value) if isinstance(value, list | tuple) else [value]
        if not values:
            raise OptionRefused(decision, inputs, f"no input in role {role!r}")
        out[role] = [_as_kind(item, decision, inputs) for item in values]
    return out


def follow_kind(
    decision: str,
    option: str | None,
    inputs: Mapping[str, Any],
    *,
    registry: Registry | None = None,
) -> Kind:
    """Return the kind an option gives for its inputs, or refuse.

    The kind states instant or period and whether there is a datum.

    `inputs` maps each input role of the option to a fact or a list of facts, each a `Kind`, a
    `Quantity` or a mapping with `kind` and `time` and, for a level that carries one, `datum`. A
    level keeps the datum of the input role its entry's `datum_from` names, and has none when that
    is `none` or the result is not a level. The entry for `input` applies to the role `source` of
    a single input that names no role itself.
    """
    registry = registry or load_registry()
    name, entry = _supported_option(registry, decision, option)
    if entry.gives != GIVES_PRODUCT:
        raise OptionRefused(decision, option, f"option {name!r} gives a result and states no kind")
    facts = _input_facts(decision, inputs)
    roles = set(entry.margins)
    mapped: dict[str, list[Kind]] = {}
    for role, values in facts.items():
        if role == SOURCE_ROLE and role not in roles and INPUT_ROLE in roles:
            role = INPUT_ROLE
        mapped.setdefault(role, []).extend(values)
    if set(mapped) != roles:
        raise OptionRefused(
            decision,
            facts,
            f"option {name!r} takes roles {sorted(roles)} and received {sorted(mapped)}",
        )
    matched: list[KindRow] = []
    for role, values in mapped.items():
        distinct = set(values)
        if len(distinct) > 1:
            raise OptionRefused(
                decision,
                values,
                f"option {name!r}: inputs in role {role!r} do not agree",
            )
        mapped[role] = list(distinct)
    normalized = {role: values[0] for role, values in mapped.items()}
    for row in entry.kinds:
        if all(_accepts_kind(row.accepts[role], normalized[role]) for role in roles):
            matched.append(row)
    if len(matched) == 1 and matched[0].gives is not None:
        gives = matched[0].gives
        datum = False
        if gives.kind == "level" and entry.datum_from not in (None, DATUM_NONE):
            datum = normalized[entry.datum_from].datum
        return Kind(gives.kind, gives.time, datum)
    description = ", ".join(f"{role}: {_fact_text(fact)}" for role, fact in sorted(normalized.items()))
    raise OptionRefused(
        decision,
        normalized,
        f"option {name!r} accepts no row for {description}",
    )


def _role_fits(count: str, number: int) -> bool:
    """Whether `number` products fit the number of products a role takes."""
    if count == "one":
        return number == 1
    if count == "at_most_one":
        return number <= 1
    if count == "one_or_more":
        return number >= 1
    return True


def _check_counts(decision: str, name: str, roles: Mapping[str, Any], numbers: Mapping[str, int]) -> None:
    for role, count in roles.items():
        number = numbers.get(role, 0)
        if not _role_fits(count, number):
            raise OptionRefused(
                decision,
                number,
                f"option {name!r} role {role!r} takes {count} product(s) and received {number}",
            )


def check_role_counts(
    decision: str, option: str | None, numbers: Mapping[str, int], *, registry: Registry | None = None
) -> None:
    """Refuse a wrong number of products in a role of a result option, whatever the products are."""
    name, entry = _supported_option(registry or load_registry(), decision, option)
    _check_counts(decision, name, entry.roles, numbers)


def check_products(
    decision: str,
    option: str | None,
    products: Mapping[str, Any],
    *,
    registry: Registry | None = None,
) -> bool:
    """Return True when the given products fit a result option, or raise OptionRefused.

    `products` maps each role to the products given in it, each a fact of its kind, instant or
    period and whether it carries a datum, as plain data: a `Kind` or a mapping with `kind`,
    `time` and `datum`. A role left out or given no product holds none. The message of a refusal
    names the option, the role, and the number of products or what the role received.
    """
    registry = registry or load_registry()
    name, entry = _supported_option(registry, decision, option)
    if entry.gives != GIVES_RESULT:
        raise OptionRefused(decision, option, f"option {name!r} gives a product, not a result")
    if not isinstance(products, Mapping):
        raise OptionRefused(decision, products, "products must be a mapping by role")
    role_facts: dict[str, list[Kind]] = {}
    for role, value in products.items():
        if role not in entry.roles:
            raise OptionRefused(
                decision,
                role,
                f"option {name!r} takes no role {role!r}; its roles are {sorted(entry.roles)}",
            )
        values = list(value) if isinstance(value, list | tuple) else [value]
        role_facts[role] = [_as_kind(item, decision, products) for item in values]
    _check_counts(decision, name, entry.roles, {role: len(facts) for role, facts in role_facts.items()})
    rows: list[KindRow] = []
    for row in entry.kinds:
        fits = True
        for role in entry.roles:
            facts = role_facts.get(role, [])
            accept = row.accepts[role]
            if not facts or accept is None:
                continue
            if not all(_accepts_kind(accept, fact) for fact in facts):
                fits = False
                break
        if fits:
            rows.append(row)
    if not rows:
        description = ", ".join(
            f"{role}: {', '.join(_fact_text(fact) for fact in facts)}"
            for role, facts in sorted(role_facts.items())
            if facts
        )
        raise OptionRefused(
            decision,
            role_facts,
            f"option {name!r} accepts no row for {description or 'no products'}",
        )
    if entry.vertical_datum == "refused":
        checked = {role for role in entry.roles if not all(row.accepts[role] is None for row in entry.kinds)}
        for role in sorted(checked):
            for fact in role_facts.get(role, []):
                if fact.datum:
                    raise OptionRefused(
                        decision,
                        fact,
                        f"option {name!r} refuses a product with a vertical datum in role {role!r}",
                    )
    return True


def _as_day(value: Any, decision: Any) -> date:
    """Return the UTC day of a date, a timestamp or an ISO text; a timestamp with no offset keeps its own day."""
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
        except ValueError as exc:
            raise RegistryError(f"decision {decision!r}: {value!r} is not a day") from exc
    if isinstance(value, datetime):
        return (value.astimezone(UTC) if value.utcoffset() is not None else value).date()
    if isinstance(value, date):
        return value
    raise RegistryError(f"decision {decision!r}: {value!r} is not a day")


def _margin_setting(option: Option, step: MethodStep, name: str) -> Any:
    if name in step.settings:
        return step.settings[name]
    declared = option.settings.get(name)
    if declared is not None and not declared.contested and not declared.supplied:
        return declared.default
    raise OptionRefused(
        step.decision,
        name,
        f"option {step.option!r}: margin setting {name!r} has no value",
    )


def _margin_count(value: Any, option: Option, step: MethodStep) -> int:
    if isinstance(value, bool):
        raise RegistryError(f"{step.decision}={step.option}: margin number {value!r} is not a whole number")
    if isinstance(value, Integral):
        if value < 0:
            raise RegistryError(f"{step.decision}={step.option}: margin number {value!r} is negative")
        return int(value)
    if isinstance(value, str):
        resolved = _margin_setting(option, step, value)
        try:
            number = _convert(resolved, "int")
        except ValueError as exc:
            raise RegistryError(f"{step.decision}={step.option}: setting {value!r} is {exc}") from exc
        if number < 0:
            raise RegistryError(f"{step.decision}={step.option}: setting {value!r} is negative")
        return number
    raise RegistryError(f"{step.decision}={step.option}: margin number {value!r} is not a whole number")


def _margin_period(margin: Margin, option: Option, step: MethodStep) -> str | None:
    value = margin.whole_period
    if value is None:
        return None
    if value in WHOLE_PERIODS:
        return value
    resolved = _margin_setting(option, step, value)
    if not isinstance(resolved, str):
        raise RegistryError(f"{step.decision}={step.option}: setting {value!r} is not a text setting")
    return resolved


def _widen(margin: Margin, option: Option, step: MethodStep, first: date, last: date) -> tuple[date, date]:
    period = _margin_period(margin, option, step)
    if period is not None:
        if period == "P1M":
            start = first.replace(day=1)
            year, month = (last.year + 1, 1) if last.month == 12 else (last.year, last.month + 1)
            end = date(year, month, 1) - timedelta(days=1)
            return start, end
        if period == "P1Y":
            return date(first.year, 1, 1), date(last.year, 12, 31)
        return first, last
    before = _margin_count(margin.days_before, option, step)
    after = _margin_count(margin.days_after, option, step)
    return first - timedelta(days=before), last + timedelta(days=after)


def _span(days: Sequence[Any]) -> tuple[date, date]:
    """Return the first and last UTC day of `days`, or raise RegistryError."""
    try:
        first_raw, last_raw = days
    except (TypeError, ValueError) as exc:
        raise RegistryError(f"days must be a first and a last day, got {days!r}") from exc
    first = _as_day(first_raw, days)
    last = _as_day(last_raw, days)
    if last < first:
        raise RegistryError(f"days {days!r} end before they start")
    return first, last


def _role_margin(registry: Registry | None, step: MethodStep, role: str) -> tuple[Option, Margin]:
    """Return the option of `step` and its margin for `role`, or raise OptionRefused."""
    _, option = _supported_option(registry or load_registry(), step.decision, step.option)
    if role == SOURCE_ROLE and role not in option.margins:
        role = INPUT_ROLE
    margin = option.margins.get(role)
    if margin is None:
        raise OptionRefused(step.decision, role, f"option {step.option!r} states no margin for this role")
    return option, margin


def margin_days(
    step: MethodStep,
    role: str,
    days: Sequence[Any],
    *,
    registry: Registry | None = None,
) -> tuple[date, date]:
    """Return the span of days that `step` reads of the input in `role` for the span `days`.

    `days` is the first and last day of the span, each a date, a timestamp or an ISO text.
    """
    option, margin = _role_margin(registry, step, role)
    return _widen(margin, option, step, *_span(days))


def margin_cells(step: MethodStep, role: str, *, registry: Registry | None = None) -> int:
    """Return the number of cells that `step` reads of the input in `role` around the result."""
    option, margin = _role_margin(registry, step, role)
    return _margin_count(margin.cells, option, step)


def days_read(
    steps: Sequence[MethodStep],
    days: Sequence[Any],
    *,
    registry: Registry | None = None,
) -> tuple[date, date]:
    """Return the span of days that `steps` read for the span `days`, widening from last to first.

    `days` is the first and last day of the span, each a date, a timestamp or an ISO text.
    """
    registry = registry or load_registry()
    first, last = _span(days)
    for step in reversed(list(steps)):
        _, option = _supported_option(registry, step.decision, step.option)
        spans = [margin_days(step, role, (first, last), registry=registry) for role in option.margins]
        first = min([first, *(start for start, _ in spans)])
        last = max([last, *(end for _, end in spans)])
    return first, last


def _shared_label(shared: Shared) -> str | None:
    """Return the shared value version, or None with a warning when a library version is not held."""
    unlisted: list[str] = []
    for name in LIBRARIES:
        try:
            running = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
        if running not in shared.libraries[name]:
            unlisted.append(f"{name} {running}")
    if unlisted:
        warnings.warn(
            f"the shared value version {shared.value_version!r} holds no version of {', '.join(unlisted)}; "
            "the shared label is recorded as missing",
            ValueVersionWarning,
            stacklevel=3,
        )
        return None
    return shared.value_version


def current_value_versions(
    steps: Sequence[MethodStep],
    *,
    registry: Registry | None = None,
) -> dict[str, Any]:
    """Return the `value_versions` that a product made now with `steps` would record.

    The label of each option used is named by its decision and its option, and the shared label
    stands beside it. A shared label is None with a `ValueVersionWarning` when a running numerical
    library version is not one that the shared entry holds.
    """
    registry = registry or load_registry()
    labels: dict[tuple[str, str], str | None] = {}
    for step in steps:
        _, entry = _supported_option(registry, step.decision, step.option)
        labels[(step.decision, step.option)] = entry.value_version
    return {
        "options": [
            {"decision": decision, "option": option, "labels": [label]}
            for (decision, option), label in sorted(labels.items())
        ],
        "shared": {"labels": [_shared_label(registry.shared)]},
    }


def resolve_source(
    quantity: str, datasets: Sequence[str] | None, *, registry: Registry | None = None
) -> tuple[str, ...]:
    """Return the selected dataset names that supply `quantity`, or raise OptionRefused."""
    entries = (registry or load_registry()).datasets
    if not any(quantity in entry.quantities for entry in entries.values()):
        raise OptionRefused(quantity, datasets, "no registered dataset provides this quantity")
    if not datasets:
        raise OptionRefused(quantity, datasets, "a dataset must be named")
    if isinstance(datasets, str) or not isinstance(datasets, Sequence):
        raise OptionRefused(quantity, datasets, "datasets must be a list of names")
    for name in datasets:
        entry = entries.get(name) if isinstance(name, str) else None
        if entry is None:
            raise OptionRefused(quantity, name, "unregistered dataset")
        if entry.state != SUPPORTED:
            raise OptionRefused(quantity, name, f"unsupported dataset (state {entry.state})")
        if quantity not in entry.quantities:
            raise OptionRefused(quantity, name, "the dataset does not provide this quantity")
    return tuple(dict.fromkeys(datasets))


def known_issue_report(*, registry: Registry | None = None) -> str:
    """Return one line for each known issue that resolving an option warns about."""
    return "\n".join(
        f"{decision}={name}: {issue}"
        for decision, entry in (registry or load_registry()).decisions.items()
        for name, option in entry.options.items()
        for issue in option.known_issues
    )
