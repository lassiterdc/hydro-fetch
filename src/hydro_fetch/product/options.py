"""The option registry: resolve a decision or a source selection, or refuse it.

``options.yaml`` lists every registered decision with its options and every registered dataset
with the quantities it provides. A selection is checked here, before anything is retrieved.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from numbers import Integral, Real
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from hydro_fetch.markers import promotable
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.profile import IMPORT_PATH_PATTERN, RELATIONS

__all__ = [
    "Dataset",
    "Decision",
    "KnownIssueWarning",
    "Option",
    "OptionRefused",
    "Quantity",
    "Registry",
    "RegistryError",
    "Setting",
    "implementation",
    "known_issue_report",
    "load_registry",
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


# Show the warning on every resolve, not once per call site; a caller's own filters still win.
warnings.simplefilter("always", KnownIssueWarning, append=True)


@dataclass(frozen=True)
class Setting:
    """One numeric or named setting of an option.

    A contested setting has no default and lists its contending `values` or `bounds`. A settled
    one has a `default` and the `ground` for it.
    """

    type: str
    contested: bool
    default: Any = None
    ground: str | None = None
    values: tuple[Any, ...] = ()
    bounds: tuple[Any, ...] = ()
    relation: str = "exact"


@dataclass(frozen=True)
class Option:
    """One option of a decision; only a supported option can be selected."""

    state: str
    implementation: str | None
    window_dependence: Mapping[str, str]
    settings: Mapping[str, Setting]
    known_issues: tuple[str, ...]
    note: str | None = None


@dataclass(frozen=True)
class Decision:
    """One methodological decision; `default` is None when a selection is required."""

    owner: str
    policy: str
    default: str | None
    ground: str | None
    options: Mapping[str, Option]


@dataclass(frozen=True)
class Quantity:
    """The facts of one quantity; a dataset that is not supported may leave them out."""

    kind: str | None = None
    time: str | None = None
    closing_file: str | None = None


@dataclass(frozen=True)
class Dataset:
    """One dataset: its quantities and their facts, its shape, how its data arose and its state."""

    state: str
    quantities: Mapping[str, Quantity]
    classes: tuple[str, ...]
    axes: tuple[str, ...]
    arose: str
    library: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class Registry:
    """The validated registry of decisions and datasets."""

    decisions: Mapping[str, Decision]
    datasets: Mapping[str, Dataset]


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
    _keys(body, ("type", "contested") if contested else ("type", "default", "ground"), ("relation",), entry)
    type_name = _member(body["type"], SETTING_TYPES, "type", entry)
    relation = _member(body.get("relation", "exact"), RELATIONS, "relation", entry)
    if not contested:
        return Setting(
            type=type_name,
            contested=False,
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
        return Setting(type=type_name, contested=True, values=converted, relation=relation)
    if type_name not in ("float", "int") or len(converted) != 2 or converted[0] > converted[1]:
        raise RegistryError(f"{entry}.contested: range must be two numbers, low then high")
    return Setting(type=type_name, contested=True, bounds=converted, relation=relation)


def _parse_option(raw: Any, entry: str) -> Option:
    body = _mapping(raw, entry)
    state = _member(body.get("state"), STATES, "state", entry)
    if state != SUPPORTED:
        note = STATE_NOTES.get(state)
        _keys(body, ("state", note) if note else ("state",), (), entry)
        return Option(
            state=state,
            implementation=None,
            window_dependence=MappingProxyType({}),
            settings=MappingProxyType({}),
            known_issues=(),
            note=_text(body[note], note, entry) if note else None,
        )
    _keys(body, ("state", "implementation", "window_dependence"), ("settings", "known_issues"), entry)
    path = _text(body["implementation"], "implementation", entry)
    if not IMPORT_PATH_PATTERN.match(path):
        raise RegistryError(f"{entry}: implementation {path!r} is not module:attribute")
    dependence = _mapping(body["window_dependence"], f"{entry}.window_dependence")
    _keys(dependence, DEPENDENCE_ARMS, (), f"{entry}.window_dependence")
    for arm, value in dependence.items():
        _member(value, DEPENDENCE, f"{arm} dependence", f"{entry}.window_dependence")
    settings = _mapping(body.get("settings", {}), f"{entry}.settings")
    issues = body.get("known_issues", [])
    return Option(
        state=state,
        implementation=path,
        window_dependence=MappingProxyType(dict(dependence)),
        settings=MappingProxyType(
            {name: _parse_setting(value, f"{entry}.settings.{name}") for name, value in settings.items()}
        ),
        known_issues=_texts(issues, "known_issues", entry) if issues != [] else (),
    )


def _parse_decision(raw: Any, entry: str) -> Decision:
    body = _mapping(raw, entry)
    policy = _member(body.get("policy"), POLICIES, "policy", entry)
    named = ("default", "ground") if policy == NAMED_DEFAULT else ()
    _keys(body, ("owner", "policy", "options", *named), (), entry)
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
    )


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


def _parse_dataset(raw: Any, entry: str) -> Dataset:
    body = _mapping(raw, entry)
    state = _member(body.get("state"), STATES, "state", entry)
    note = STATE_NOTES.get(state)
    required = ("state", "quantities", "classes", "axes", "arose", *((note,) if note else ()))
    _keys(body, required, ("library",), entry)
    quantities = _mapping(body["quantities"], f"{entry}.quantities")
    if not quantities:
        raise RegistryError(f"{entry}: quantities must not be empty")
    return Dataset(
        state=state,
        quantities=MappingProxyType(
            {
                name: _parse_quantity(value, state == SUPPORTED, f"{entry}.quantities.{name}")
                for name, value in quantities.items()
            }
        ),
        classes=_texts(body["classes"], "classes", entry),
        axes=_texts(body["axes"], "axes", entry),
        arose=_text(body["arose"], "arose", entry),
        library=_text(body["library"], "library", entry) if "library" in body else None,
        note=_text(body[note], note, entry) if note else None,
    )


@cache
def _load_cached(path_text: str) -> Registry:
    path = Path(path_text)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RegistryError(f"registry {path}: cannot read: {exc}") from exc
    body = _mapping(raw, "registry")
    _keys(body, ("decisions", "datasets"), (), "registry")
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
    """Return every declared setting of an option with its value converted to the declared type."""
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
            out[name] = setting.default
            continue
        try:
            out[name] = _convert(given[name], setting.type)
        except ValueError as exc:
            raise OptionRefused(decision, given[name], f"setting {name!r} is {exc}") from exc
    return out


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
    step = MethodStep(decision, name, _resolve_settings(decision, option.settings, settings))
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
