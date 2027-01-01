"""The model of `fetch.yaml`: its form, its choices against the registry, and its JSON Schema.

A model validated without a context checks form alone, which is what the JSON Schema states.
Validated with a registry as context, it also checks the choices of each product entry and the
labels of its datasets and steps. One pass collects form, registry and cross-reference problems.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from hydro_fetch.product.options import Registry
from hydro_fetch.query import entries, rules
from hydro_fetch.query.extent import Extent
from hydro_fetch.query.machine_file import MachineFile
from hydro_fetch.query.store_list import StoreList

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


Date_ = Annotated[date, BeforeValidator(entries.as_date)]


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

Datum = Annotated[str, StringConstraints(pattern=entries.DATUM_PATTERN)]


class Agency(StrEnum):
    """The closed list of station agencies; the plan that adds an adapter adds its name."""

    noaa_coops = "noaa_coops"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="wrap")
    @classmethod
    def _run_rules(cls, raw: Any, handler: Callable[[Any], Any], info: ValidationInfo) -> Any:
        return rules.validated(cls.__name__, raw, handler, registry=_registry_of(info), preserved=_preserved_of(info))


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


class NamedPeriodTable(_Model):
    """The table of named periods a wanted result points to; periods may overlap."""

    periods: list[NamedPeriod] = Field(min_length=1, description="Named periods.")


class Limits(_Model):
    lower: Number | None = Field(default=None, description="Lower bound of the result.")
    upper: Number | None = Field(default=None, description="Upper bound of the result.")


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


_SCHEMAS: dict[str, type[BaseModel]] = {"fetch": FetchConfig, "stores": StoreList, "machine": MachineFile}


def schema(name: str = "fetch") -> dict[str, Any]:
    """Return the JSON Schema of `fetch.yaml`, of the store list or of a machine file."""
    body = _SCHEMAS[name].model_json_schema()
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **body}


def schema_bytes(name: str = "fetch") -> bytes:
    """Return the bytes the command prints and the estate holds."""
    return (json.dumps(schema(name), indent=2, sort_keys=True) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    """Print the JSON Schema of the file named by the one word, `fetch.yaml` without a word."""
    words = sys.argv[1:] if argv is None else argv
    name = words[0] if words else "fetch"
    if len(words) > 1 or name not in _SCHEMAS:
        sys.stderr.write(f"usage: python -m hydro_fetch.query.config [{'|'.join(_SCHEMAS)}]\n")
        return 2
    sys.stdout.write(schema_bytes(name).decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
