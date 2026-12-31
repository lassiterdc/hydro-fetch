"""The model of `fetch.yaml`: its form, its choices against the registry, and its JSON Schema.

A model validated without a context checks form alone, which is what the JSON Schema states.
Validated with a registry as context, it also checks the choices of each product entry and the
labels of its datasets and steps. One pass collects form, registry and cross-reference problems.
"""

from __future__ import annotations

import json
import math
import re
import sys
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from hydro_fetch.product.options import KnownIssueWarning, Registry
from hydro_fetch.query import entries, results
from hydro_fetch.query.extent import Extent

__all__ = [
    "FetchConfig",
    "NamedPeriodTable",
    "WantedResult",
    "schema",
    "schema_bytes",
]


def _registry_of(info: ValidationInfo) -> Registry | None:
    context = info.context
    if context is None:
        return None
    if isinstance(context, Registry):
        return context
    if isinstance(context, entries.Preserved):
        return context.registry
    raise TypeError("the validation context must be a registry from hydro_fetch.product.options")


def _preserved_of(info: ValidationInfo) -> entries.Preserved | None:
    return info.context if isinstance(info.context, entries.Preserved) else None


_DATE_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _as_date(value: Any) -> date:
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


Date_ = Annotated[date, BeforeValidator(_as_date)]


def _as_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("must be a finite number")
    return number


Number = Annotated[float, BeforeValidator(_as_number)]
Text = Annotated[str, StringConstraints(min_length=1)]

_D = r"[0-9]+(?:\.[0-9]+)?"
_DATE_PART = (
    rf"(?:{_D}Y(?:{_D}M)?(?:{_D}W)?(?:{_D}D)?"
    rf"|{_D}M(?:{_D}W)?(?:{_D}D)?"
    rf"|{_D}W(?:{_D}D)?"
    rf"|{_D}D)"
)
_TIME_PART = rf"T(?:{_D}H(?:{_D}M)?(?:{_D}S)?|{_D}M(?:{_D}S)?|{_D}S)"
TIMESTEP_PATTERN = rf"^P(?:{_DATE_PART}(?:{_TIME_PART})?|{_TIME_PART})$"
Timestep = Annotated[str, StringConstraints(pattern=TIMESTEP_PATTERN)]

SHA256_PATTERN = r"^[0-9a-f]{64}$"
Sha256 = Annotated[str, StringConstraints(pattern=SHA256_PATTERN)]

STORES_PATTERN = r"^([^/]+/)*stores\.yaml$"
StoresFile = Annotated[str, StringConstraints(pattern=STORES_PATTERN)]

_NO_DATUM_WORDS = r"(?:[Nn][Oo][Nn][Ee]|[Nn][Uu][Ll][Ll]|[Uu][Nn][Kk][Nn][Oo][Ww][Nn])"
DATUM_PATTERN = rf"^(?:[0-9A-Z]+|\s*{_NO_DATUM_WORDS}\s*|\s*)$"


Datum = Annotated[str, StringConstraints(pattern=DATUM_PATTERN)]


class Agency(StrEnum):
    """The closed list of station agencies; the plan that adds an adapter adds its name."""

    noaa_coops = "noaa_coops"


def _form_errors(raw: Any, handler: Callable[[Any], Any]) -> tuple[list[Any], Any]:
    """Run the form checks and return their errors beside the value, so a later check can add its own."""
    try:
        return [], handler(raw)
    except ValidationError as exc:
        return list(exc.errors()), None


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Buffer(_Model):
    distance: Number = Field(ge=0, description="Distance the location is grown by.")
    unit: Literal["km", "degrees"] = Field(
        description="Unit of the distance: km on the ground, or degrees of latitude and longitude.",
    )


class PointsLocation(_Model):
    points: Text = Field(description="Path of a vector file of points.")
    buffer: Buffer = Field(description="Buffer around the points, required to derive the area of interest.")


class PolygonLocation(_Model):
    polygon: Text = Field(description="Path of a vector file holding the polygon.")
    buffer: Buffer | None = Field(default=None, description="Optional buffer around the polygon.")


def _location_from(value: Any) -> Any:
    """Return the location branch the raw mapping names, so one fault gives one refusal."""
    if isinstance(value, PointsLocation | PolygonLocation):
        return value
    if isinstance(value, Mapping):
        if "points" in value:
            return PointsLocation.model_validate(value)
        if "polygon" in value:
            return PolygonLocation.model_validate(value)
    raise ValueError("must be points with a buffer, or a polygon")


Location = Annotated[PointsLocation | PolygonLocation, BeforeValidator(_location_from)]


class TimeRange(_Model):
    first: Date_ | None = Field(default=None, description="First UTC day, inclusive.")
    last: Date_ | None = Field(default=None, description="Last UTC day, inclusive.")


class Station(_Model):
    agency: Agency = Field(description="Agency that gives the station its identifier.")
    id: Text = Field(description="Identifier of the station as its agency gives it.")


class Features(_Model):
    file: Text = Field(description="Path of the vector file holding the features.")
    name_column: Text = Field(description="Column that holds the names of the features.")
    named_by: Text = Field(description="Who gave the features their names.")


class Step(_Model):
    decision: Text = Field(description="Name of the methodological decision in the registry.")
    option: Text | None = Field(
        default=None, description="Option of the decision; left out when the registry has a default."
    )
    settings: dict[str, Any] = Field(default_factory=dict, description="Settings of the option.")
    inputs: dict[str, Text] = Field(
        default_factory=dict,
        description="Further inputs of the step: each role mapped to the label of an entry.",
    )

    @model_validator(mode="wrap")
    @classmethod
    def _check_choice(cls, raw: Any, handler: Callable[[Any], Any], info: ValidationInfo) -> Any:
        errors, value = _form_errors(raw, handler)
        registry = _registry_of(info)
        # With preserved methods the choices are checked after the paired steps are replaced.
        if registry is not None and _preserved_of(info) is None and isinstance(raw, Mapping):
            decision, option, settings = raw.get("decision"), raw.get("option"), raw.get("settings", {})
            if isinstance(decision, str) and isinstance(option, str | None) and isinstance(settings, Mapping):
                try:
                    entries.resolve_step(decision, option, settings, registry=registry)
                except ValueError as exc:
                    errors.append(_problem((), str(exc), raw))
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors)
        return value


class ProductEntry(_Model):
    quantity: Text = Field(description="Quantity the product holds.")
    datasets: list[Text] | None = Field(
        default=None,
        min_length=1,
        description="Datasets that supply the quantity, in order.",
    )
    input: Text | None = Field(default=None, description="Label of another entry this entry starts from.")
    class_: Text = Field(alias="class", description="Product class.")
    timestep: Timestep = Field(description="Time step as an ISO 8601 duration.")
    steps: list[Step] = Field(description="Method choices in the order they are applied.")
    stations: list[Station] | None = Field(
        default=None,
        description="Stations the product is measured at; an entry with stations needs no location.",
    )
    datum: Annotated[Datum | None, BeforeValidator(entries.datum_text)] = Field(
        default=None,
        validate_default=True,
        description="Name of the vertical datum, in capital letters and digits; none, null and unknown are no datum.",
    )
    features: Features | None = Field(default=None, description="Feature file, name column and who named them.")

    @field_validator("datasets")
    @classmethod
    def _check_datasets(cls, value: list[str] | None, info: ValidationInfo) -> list[str] | None:
        if value is None:
            return value
        registry = _registry_of(info)
        quantity = info.data.get("quantity")
        if registry is None:
            return value
        if quantity is None:
            for name in value:
                entries.check_dataset(name, registry=registry)
            return value
        entries.resolve_datasets(quantity, value, registry=registry)
        return value

    @field_validator("datum", mode="after")
    @classmethod
    def _check_datum(cls, value: str | None, info: ValidationInfo) -> str | None:
        registry = _registry_of(info)
        datasets = info.data.get("datasets")
        quantity = info.data.get("quantity")
        if registry is None or datasets is None or quantity is None:
            return value
        entries.check_datum(quantity, datasets, value, registry=registry)
        return value


class LostDay(_Model):
    dataset: Text = Field(description="Dataset the lost day belongs to.")
    day: Date_ = Field(description="UTC day accepted as lost.")

    @field_validator("dataset")
    @classmethod
    def _known_dataset(cls, value: str, info: ValidationInfo) -> str:
        registry = _registry_of(info)
        if registry is not None:
            entries.check_dataset(value, registry=registry)
        return value


class ExcludedPeriod(_Model):
    dataset: Text | None = Field(default=None, description="Dataset the period is left out of.")
    product: Text | None = Field(default=None, description="Product entry the period is left out of.")
    first: Date_ = Field(description="First UTC day left out, inclusive.")
    last: Date_ = Field(description="Last UTC day left out, inclusive.")

    @field_validator("dataset")
    @classmethod
    def _known_dataset(cls, value: str | None, info: ValidationInfo) -> str | None:
        registry = _registry_of(info)
        if registry is not None and value is not None:
            entries.check_dataset(value, registry=registry)
        return value


class Delivery(_Model):
    product: Text = Field(description="Label of the product entry to deliver.")
    form: Text = Field(description="Form the product is delivered in.")
    settings: dict[str, Any] = Field(description="Settings of the delivery form.")


class Measure(_Model):
    measure: Text = Field(description="Name of the measure.")
    settings: dict[str, Any] = Field(description="Settings of the measure.")


class Period(_Model):
    first: Date_ = Field(description="First UTC day of the period, inclusive.")
    last: Date_ = Field(description="Last UTC day of the period, inclusive.")


class Choice(_Model):
    name: Text = Field(description="Name of the method or reducer.")
    settings: dict[str, Any] = Field(default_factory=dict, description="Its settings.")


def _named_choice(value: Any) -> Any:
    """Return the branch the raw value names, so one fault gives one refusal."""
    if isinstance(value, Choice):
        return value
    if isinstance(value, str):
        if not value:
            raise ValueError("must be a non-empty string")
        return value
    if isinstance(value, Mapping):
        return Choice.model_validate(value)
    raise ValueError("must be a name or {name, settings}")


NamedChoice = Annotated[Text | Choice, BeforeValidator(_named_choice)]


class Matching(_Model):
    method: NamedChoice = Field(description="Method that brings a variant to the baseline, alone or with settings.")
    reducer: NamedChoice = Field(description="Reducer over the matched places and times, alone or with settings.")
    smallest_share: Number = Field(ge=0, le=1, description="Smallest share of matched values a row must rest on.")


class StoreProduct(_Model):
    store: Text = Field(description="Name of a store in the store list.")
    product: Text = Field(description="Product of that store.")


def _product_ref(value: Any) -> Any:
    """Return the product reference branch the raw value names, so one fault gives one refusal."""
    if isinstance(value, StoreProduct):
        return value
    if isinstance(value, str):
        if not value:
            raise ValueError("must be a non-empty string")
        return value
    if isinstance(value, Mapping):
        return StoreProduct.model_validate(value)
    raise ValueError("must be a label or {store, product}")


_PERIOD_LIST = TypeAdapter(Annotated[list[Period], Field(min_length=1)])


def _periods_from(value: Any) -> Any:
    """Return the periods branch the raw value names, so one fault gives one refusal."""
    if isinstance(value, Period):
        return value
    if isinstance(value, list):
        return _PERIOD_LIST.validate_python(value)
    if isinstance(value, Mapping):
        return Period.model_validate(value)
    raise ValueError("must be a period or a list of periods")


ProductRef = Annotated[Text | StoreProduct, BeforeValidator(_product_ref)]
Periods = Annotated[Period | Annotated[list[Period], Field(min_length=1)], BeforeValidator(_periods_from)]


class Comparison(_Model):
    name: Text = Field(description="Name of the set.")
    baseline: ProductRef = Field(description="Product the variants are held against: a label or {store, product}.")
    variants: list[ProductRef] = Field(min_length=1, description="Products held against the baseline.")
    yardstick: ProductRef | None = Field(
        default=None,
        description="Product the baseline and every variant are also held against, at most one.",
    )
    periods: Periods = Field(description="Periods the comparison covers.")
    measures: list[Measure] = Field(min_length=1, description="Measures with their settings.")
    matching: Matching = Field(description="How products are brought to the baseline.")


PeriodRule = Literal["whole_span", "each_year", "each_month", "month_of_year"]
_PERIOD_RULE = TypeAdapter(PeriodRule)


class PeriodTable(_Model):
    table: Text = Field(description="Path of the table of named periods.")


def _result_periods(value: Any) -> Any:
    """Return the branch the raw value names, so one fault gives one refusal."""
    if isinstance(value, PeriodTable):
        return value
    if isinstance(value, Mapping):
        return PeriodTable.model_validate(value)
    return _PERIOD_RULE.validate_python(value)


ResultPeriod = Annotated[PeriodRule | PeriodTable, BeforeValidator(_result_periods)]
_RESULT_PERIOD_LIST = TypeAdapter(Annotated[list[ResultPeriod], Field(min_length=1)])


def _result_period_list(value: Any) -> Any:
    if isinstance(value, list):
        return _RESULT_PERIOD_LIST.validate_python(value)
    return _result_periods(value)


ResultPeriods = Annotated[
    PeriodRule | PeriodTable | Annotated[list[ResultPeriod], Field(min_length=1)],
    BeforeValidator(_result_period_list),
]


def _instant(value: Any) -> datetime:
    """Read a UTC time or day; a text without an offset is UTC."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"is not a time: {value}") from exc
    elif isinstance(value, date) and not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    if not isinstance(value, datetime):
        raise ValueError("must be a time in ISO 8601 form")
    return value if value.tzinfo else value.replace(tzinfo=UTC)


Instant = Annotated[datetime, BeforeValidator(_instant)]


class NamedPeriod(_Model):
    name: Text = Field(description="Name of the period.")
    start: Instant = Field(description="Start of the period, UTC.")
    end: Instant = Field(description="End of the period, UTC.")

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.end < self.start:
            raise ValueError(f"period {self.name!r} ends before it starts")
        return self


class NamedPeriodTable(_Model):
    """The table of named periods a wanted result points to; periods may overlap."""

    periods: list[NamedPeriod] = Field(min_length=1, description="Named periods.")

    @model_validator(mode="wrap")
    @classmethod
    def _unique_names(cls, raw: Any, handler: Callable[[Any], Any]) -> Any:
        errors: list[Any] = []
        value: Any = None
        try:
            value = handler(raw)
        except ValidationError as exc:
            errors.extend(exc.errors())
        rows = raw.get("periods") if isinstance(raw, Mapping) else None
        if isinstance(rows, list):
            names = [row["name"] for row in rows if isinstance(row, Mapping) and isinstance(row.get("name"), str)]
            twice = sorted({name for name in names if names.count(name) > 1})
            if twice:
                message = f"period names stand twice: {', '.join(map(repr, twice))}"
                errors.append(_problem(("periods",), message, twice))
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors)
        return value


class Limits(_Model):
    lower: Number | None = Field(default=None, description="Lower bound of the result.")
    upper: Number | None = Field(default=None, description="Upper bound of the result.")

    @model_validator(mode="wrap")
    @classmethod
    def _check_bounds(cls, raw: Any, handler: Callable[[Any], Any]) -> Any:
        errors, value = _form_errors(raw, handler)
        if isinstance(raw, Mapping):
            lower, upper = raw.get("lower"), raw.get("upper")
            if lower is None and upper is None:
                errors.append(_problem((), "a limit has a lower bound, an upper bound or both", raw))
            if isinstance(lower, int | float) and isinstance(upper, int | float) and lower > upper:
                errors.append(_problem((), f"lower bound {lower} lies above upper bound {upper}", raw))
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors)
        return value


class ResultOption(_Model):
    option: Text = Field(description="Check, description or comparison asked for.")
    settings: dict[str, Any] = Field(default_factory=dict, description="Settings of the option.")
    limits: Limits | None = Field(default=None, description="Bounds; only with them does a result pass or fail.")


_ROLE_LIST = TypeAdapter(Annotated[list[Text], Field(min_length=1)])


def _role_labels(value: Any) -> Any:
    """Return the branch the raw value names, so one fault gives one refusal."""
    if isinstance(value, list):
        return _ROLE_LIST.validate_python(value)
    if isinstance(value, str) and value:
        return value
    raise ValueError("must be a label or a list of labels")


RoleLabels = Annotated[Text | Annotated[list[Text], Field(min_length=1)], BeforeValidator(_role_labels)]


class Alignment(_Model):
    to: Text = Field(description="Label of the entry that gives the grid and the time step.")
    method: Choice = Field(description="Method that brings the other product there.")
    reducer: Choice = Field(description="Reducer over the matched places and times.")


class ResultGroup(_Model):
    products: dict[Text, RoleLabels] = Field(
        min_length=1, description="Each role mapped to the label of an entry, or to a list of labels."
    )
    periods: ResultPeriods = Field(description="A period rule or a table of named periods, or a list of them.")
    smallest_share: Number = Field(ge=0, le=1, description="Smallest share of values a result must rest on.")
    options: list[ResultOption] = Field(min_length=1, description="Results wanted of these products.")
    alignment: Alignment | None = Field(default=None, description="How the products of a comparison are aligned.")

    def wanted(self) -> list[WantedResult]:
        """The wanted results of this group, one per option."""
        return [
            WantedResult(
                self.products,
                self.periods,
                self.smallest_share,
                self.alignment,
                item.option,
                item.settings,
                item.limits,
            )
            for item in self.options
        ]


@dataclass(frozen=True)
class WantedResult:
    """One wanted result with everything its group states once."""

    products: Mapping[str, str | list[str]]
    periods: PeriodRule | PeriodTable | list[ResultPeriod]
    smallest_share: float
    alignment: Alignment | None
    option: str
    settings: Mapping[str, Any]
    limits: Limits | None


def _problem(loc: tuple[Any, ...], message: str, value: Any) -> dict[str, Any]:
    return {
        "type": "value_error",
        "loc": loc,
        "msg": f"Value error, {message}",
        "input": value,
        "ctx": {"error": ValueError(message)},
    }


def _entry_mappings(raw: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    raw_products = raw.get("products")
    if not isinstance(raw_products, Mapping):
        return []
    return [
        (label, entry) for label, entry in raw_products.items() if isinstance(label, str) and isinstance(entry, Mapping)
    ]


def _try_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return _as_date(value)
        except ValueError:
            return None
    return None


def _period_list(value: Any) -> list[tuple[Any, Any]]:
    """Return `(loc_suffix, item)` pairs for a periods field that is one period or a list of them."""
    if isinstance(value, Mapping):
        return [((), value)]
    if isinstance(value, list):
        return [((index,), item) for index, item in enumerate(value) if isinstance(item, Mapping)]
    return []


def _store_in(value: Any) -> bool:
    return isinstance(value, Mapping) and "store" in value


def _cross_checks(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the T2 checks read from the raw mapping, so they join form and registry problems."""
    problems: list[dict[str, Any]] = []
    product_entries = _entry_mappings(raw)
    products = raw.get("products")
    all_labels = {label for label in products if isinstance(label, str)} if isinstance(products, Mapping) else set()

    extent = raw.get("extent")
    location = raw.get("location")

    # X1, X2, X3 and X9 on the entries.
    for label, entry in product_entries:
        has_datasets = entry.get("datasets") is not None
        has_input = entry.get("input") is not None
        if has_datasets == has_input:
            problems.append(
                _problem(
                    ("products", label),
                    "an entry has exactly one of datasets and input",
                    {"datasets": entry.get("datasets"), "input": entry.get("input")},
                )
            )
        if has_input:
            stated = entry.get("datum")
            try:
                datum = entries.datum_text(stated) if stated is not None else None
            except ValueError:
                datum = None
            if datum is not None:
                problems.append(
                    _problem(
                        ("products", label, "datum"),
                        "an entry that starts from input states no datum",
                        stated,
                    )
                )
        if not entry.get("stations") and location is None and extent != Extent.full_domain:
            problems.append(
                _problem(
                    ("products", label),
                    "an entry without stations needs a location, unless extent is full_domain",
                    entry.get("stations"),
                )
            )

    if any(entry.get("datasets") is not None for _, entry in product_entries) and "raw_store" not in raw:
        problems.append(
            _problem(
                ("raw_store",),
                "raw_store is stated when an entry names a dataset; write null to read from stores alone",
                raw.get("raw_store"),
            )
        )

    # X4 in time, excluded_periods and comparisons.
    declared_time = raw.get("time")
    if isinstance(declared_time, Mapping):
        first = _try_date(declared_time.get("first"))
        last = _try_date(declared_time.get("last"))
        if first is not None and last is not None and first > last:
            problems.append(
                _problem(("time",), f"first {first.isoformat()} is after last {last.isoformat()}", declared_time)
            )

    excluded = raw.get("excluded_periods")
    if isinstance(excluded, list):
        for index, item in enumerate(excluded):
            if not isinstance(item, Mapping):
                continue
            first = _try_date(item.get("first"))
            last = _try_date(item.get("last"))
            if first is not None and last is not None and first > last:
                problems.append(
                    _problem(
                        ("excluded_periods", index),
                        f"first {first.isoformat()} is after last {last.isoformat()}",
                        item,
                    )
                )
            # X7 and X5 on the excluded period.
            has_dataset = item.get("dataset") is not None
            has_product = item.get("product") is not None
            if has_dataset == has_product:
                problems.append(
                    _problem(
                        ("excluded_periods", index),
                        "an excluded period has exactly one of dataset and product",
                        {"dataset": item.get("dataset"), "product": item.get("product")},
                    )
                )
            product = item.get("product")
            if isinstance(product, str) and product not in all_labels:
                problems.append(
                    _problem(("excluded_periods", index, "product"), f"unknown product label {product!r}", product)
                )

    # Roles of wanted results name entries of this file only.
    groups = raw.get("wanted_results")
    if isinstance(groups, list):
        for index, group in enumerate(groups):
            if not isinstance(group, Mapping):
                continue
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
                if isinstance(name, str) and name not in all_labels:
                    problems.append(
                        _problem(
                            ("wanted_results", index, *suffix),
                            f"group {index}, {what}: {name!r} is no product entry of this file",
                            name,
                        )
                    )

    deliveries = raw.get("deliveries")
    if isinstance(deliveries, list):
        for index, item in enumerate(deliveries):
            if not isinstance(item, Mapping):
                continue
            product = item.get("product")
            if isinstance(product, str) and product not in all_labels:
                problems.append(
                    _problem(("deliveries", index, "product"), f"unknown product label {product!r}", product)
                )

    comparisons = raw.get("comparisons")
    names: set[str] = set()
    names_stores = raw.get("raw_store") is not None
    if isinstance(comparisons, list):
        for index, item in enumerate(comparisons):
            if not isinstance(item, Mapping):
                continue
            name = item.get("name")
            if isinstance(name, str):
                if name in names:
                    problems.append(
                        _problem(("comparisons", index, "name"), f"comparison name {name!r} stands twice", name)
                    )
                names.add(name)
            # X4 on the periods of the comparison.
            for suffix, period in _period_list(item.get("periods")):
                first = _try_date(period.get("first"))
                last = _try_date(period.get("last"))
                if first is not None and last is not None and first > last:
                    problems.append(
                        _problem(
                            ("comparisons", index, "periods", *suffix),
                            f"first {first.isoformat()} is after last {last.isoformat()}",
                            period,
                        )
                    )
            # X5 and X10 on the products of the comparison.
            for key in ("baseline", "yardstick"):
                value = item.get(key)
                if isinstance(value, str) and value not in all_labels:
                    problems.append(_problem(("comparisons", index, key), f"unknown product label {value!r}", value))
                names_stores = names_stores or _store_in(value)
            variants = item.get("variants")
            if isinstance(variants, list):
                for position, value in enumerate(variants):
                    if isinstance(value, str) and value not in all_labels:
                        problems.append(
                            _problem(
                                ("comparisons", index, "variants", position),
                                f"unknown product label {value!r}",
                                value,
                            )
                        )
                    names_stores = names_stores or _store_in(value)

    if names_stores and raw.get("stores_file") is None:
        problems.append(
            _problem(
                ("stores_file",),
                "stores_file is stated when raw_store or a comparison names a store",
                raw.get("stores_file"),
            )
        )
    return problems


def _accepted(entry: Mapping[str, Any], registry: Registry) -> bool:
    """Whether the form and the registry checks of an entry alone accept it."""
    try:
        with warnings.catch_warnings():
            # The check of the file has shown them.
            warnings.simplefilter("ignore", KnownIssueWarning)
            ProductEntry.model_validate(entry, context=registry)
    except ValidationError:
        return False
    return True


def _checked_entries(raw: Mapping[str, Any], registry: Registry, preserved: entries.Preserved | None) -> dict[str, Any]:
    """Return the entries a result can be checked against, with preserved steps in place."""
    found = dict(_entry_mappings(raw))
    if preserved is not None:
        for (label, index), step in preserved.steps.items():
            entry = found.get(label)
            if entry is not None:
                steps = list(entry["steps"])
                steps[index] = {**steps[index], "option": step.option, "settings": dict(step.settings)}
                found[label] = {**entry, "steps": steps}
    return {label: entry for label, entry in found.items() if _accepted(entry, registry)}


def _result_problems(
    raw: Mapping[str, Any],
    named: list[tuple[tuple[Any, ...], str, Any]],
    registry: Registry,
    preserved: entries.Preserved | None,
) -> list[dict[str, Any]]:
    """Check each wanted result against the entries of the file.

    A result of a faulty group or entry, or with a name that several decisions share, is passed
    over, since that problem is named already.
    """
    groups = raw.get("wanted_results")
    if not isinstance(groups, list):
        return []
    # The places of the shared names: an option of a group, or the alignment of a group.
    shared_options = {(loc[1], loc[3]) for loc, _, _ in named if loc[0] == "wanted_results" and loc[2] == "options"}
    shared_groups = {loc[1] for loc, _, _ in named if loc[0] == "wanted_results" and loc[2] == "alignment"}
    products = _checked_entries(raw, registry, preserved)
    problems: list[dict[str, Any]] = []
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
                problems.append(
                    _problem(
                        ("wanted_results", index, "options", position),
                        f"group {index}, option {wanted.option!r}: {found.where}: {found.message}",
                        found.value,
                    )
                )
    return problems


class FetchConfig(_Model):
    """One project instance: its location, time span, product entries and accepted lists."""

    location: Location | None = Field(
        default=None,
        description="Points with a required buffer, or a polygon with an optional one.",
    )
    extent: Extent | None = Field(default=None, description="Retrieve the full domain, a rectangle or a shape.")
    time: TimeRange | None = Field(default=None, description="First and last UTC day of the request.")
    products: dict[str, ProductEntry] = Field(
        min_length=1,
        description="Product entries by label.",
    )
    lost_days: list[LostDay] = Field(
        default_factory=list,
        description="Days accepted as lost, each with a dataset and a UTC day.",
    )
    excluded_periods: list[ExcludedPeriod] = Field(
        default_factory=list,
        description="Periods left out of a dataset or a product.",
    )
    quality_flags: dict[Text, Annotated[list[Text], Field(min_length=1)]] = Field(
        default_factory=dict,
        description="Quality flags named for a dataset; checked by form only.",
    )
    wanted_results: list[ResultGroup] = Field(
        default_factory=list,
        description="Results wanted about products, in groups; options are checked against the registry later.",
    )
    deliveries: list[Delivery] = Field(
        default_factory=list,
        description="Deliveries of a product; their settings are checked by delivery.",
    )
    comparisons: list[Comparison] = Field(
        default_factory=list,
        description="Sets that hold products against one baseline.",
    )
    accepted_changes: list[Sha256] = Field(
        default_factory=list,
        description="Digests of accepted lists of changes.",
    )
    raw_store: Text | None = Field(
        default=None,
        description="Name of the raw-retrieval store, or null when the project reads from stores alone.",
    )
    retain_raw: StrictBool = Field(description="Whether raw downloads outlive the run.")
    stores_file: StoresFile | None = Field(
        default=None,
        description="Path of the store list, ending in stores.yaml.",
    )

    @property
    def results(self) -> list[WantedResult]:
        """The wanted results, one per option of each group."""
        return [result for group in self.wanted_results for result in group.wanted()]

    @field_validator("products", mode="wrap")
    @classmethod
    def _check_products(cls, raw: Any, handler: Callable[[Any], Any], info: ValidationInfo) -> Any:
        errors: list[Any] = []
        value: Any = None
        try:
            value = handler(raw)
        except ValidationError as exc:
            errors.extend(exc.errors())
            value = None
        if isinstance(raw, Mapping):
            registry = _registry_of(info)
            chosen = (
                entries.choice_problems(raw, registry=registry, preserved=_preserved_of(info))
                if registry is not None
                else []
            )
            for loc, message, item in [*entries.input_problems(raw), *entries.circle_problems(raw), *chosen]:
                errors.append(_problem(loc, message, item))
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors)
        return value

    @model_validator(mode="wrap")
    @classmethod
    def _join_problems(cls, raw: Any, handler: Callable[[Any], Any], info: ValidationInfo) -> Any:
        errors: list[Any] = []
        value: Any = None
        try:
            value = handler(raw)
        except ValidationError as exc:
            errors.extend(exc.errors())
            value = None
        if isinstance(raw, Mapping):
            errors.extend(_cross_checks(raw))
            registry = _registry_of(info)
            if registry is not None:
                named = entries.name_problems(raw, registry=registry)
                errors.extend(_problem(*found) for found in named)
                errors.extend(_result_problems(raw, named, registry, _preserved_of(info)))
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors)
        return value


def schema() -> dict[str, Any]:
    """Return the JSON Schema of `fetch.yaml`."""
    body = FetchConfig.model_json_schema()
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **body}


def schema_bytes() -> bytes:
    """Return the bytes the command prints and the estate holds."""
    return (json.dumps(schema(), indent=2, sort_keys=True) + "\n").encode("utf-8")


def main() -> int:
    """Print the JSON Schema of `fetch.yaml`."""
    sys.stdout.write(schema_bytes().decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
