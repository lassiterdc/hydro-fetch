"""The form of a coverage listing, the sorting of a span into day states and what inputs need.

A coverage listing states, for one dataset and one look-up, the run of UTC days that was asked for,
what the source said about each of those days, and the files it listed. A day the listing did not
look up, and a day it looked up without an answer, is unknown to the caller.

A listed day is a day of a dataset the project accepts as lost. Its file is not waited for.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Any, Self

from pydantic import AwareDatetime, BaseModel, Field, model_validator

__all__ = [
    "CoverageFile",
    "CoverageListing",
    "DayState",
    "InputDays",
    "NeedState",
    "days_of",
    "input_days",
    "product_day_state",
]


class DayState(StrEnum):
    """What a look-up found for one day."""

    published = "published"
    not_published = "not_published"
    unanswered = "unanswered"


class CoverageFile(BaseModel):
    """One file a look-up listed: its name, the days and the area it holds, and its mark."""

    name: str
    days: list[date]
    area: Any
    mark: str | None = None


class CoverageListing(BaseModel):
    """The run of days one dataset was looked up for, what the source said of each, and its files.

    The run is stated by `first` and `last`, and `days` maps exactly each day of that run to its
    state. `looked_up_at` is always given by the caller, so nothing here reads the clock.
    """

    dataset: str
    station: str | None = None
    first: date
    last: date
    looked_up_at: AwareDatetime
    days: dict[date, DayState]
    files: list[CoverageFile] = Field(default_factory=list)

    @model_validator(mode="after")
    def _days_are_the_run(self) -> Self:
        if self.first > self.last:
            raise ValueError(f"the run starts after it ends: {self.first.isoformat()} to {self.last.isoformat()}")
        span = [self.first + timedelta(days=step) for step in range((self.last - self.first).days + 1)]
        expected = set(span)
        missing = [day for day in span if day not in self.days]
        outside = sorted(day for day in self.days if day not in expected)
        problems: list[str] = []
        if missing:
            problems.append("no state for " + ", ".join(day.isoformat() for day in missing))
        if outside:
            problems.append(
                f"outside the run of {self.first.isoformat()} to {self.last.isoformat()}: "
                + ", ".join(day.isoformat() for day in outside)
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self


def days_of(listing: CoverageListing, first: date, last: date) -> tuple[list[date], list[date], list[date]]:
    """Sort the days from first to last into published, not published and unknown.

    An unanswered day inside the run the listing looked up is unknown, and so is a day outside it.
    """
    published: list[date] = []
    unpublished: list[date] = []
    unknown: list[date] = []
    for step in range(max((last - first).days + 1, 0)):
        day = first + timedelta(days=step)
        state = listing.days.get(day) if listing.first <= day <= listing.last else None
        if state is DayState.published:
            published.append(day)
        elif state is DayState.not_published:
            unpublished.append(day)
        else:
            unknown.append(day)
    return published, unpublished, unknown


class NeedState(StrEnum):
    """Whether what one input, or one product day, waits for is there."""

    published = "published"
    not_published = "not_published"
    unknown = "unknown"
    accepted_as_lost = "accepted_as_lost"


@dataclass(frozen=True)
class InputDays:
    """What one input needs of its source for some needed days. Every run of days is in order.

    `awaited` are the days whose files are waited for and `read` the days whose files are read.
    `listed` are the needed days that are listed, and `listed_after` the listed days that are not
    needed but whose files close a needed day, kept as a fact about those files.
    """

    awaited: tuple[date, ...]
    read: tuple[date, ...]
    listed: tuple[date, ...]
    listed_after: tuple[date, ...]
    state: NeedState


def _combined(states: Collection[NeedState]) -> NeedState:
    """The state of a whole from the states of its parts; a whole with nothing to wait for is lost."""
    if all(state is NeedState.accepted_as_lost for state in states):
        return NeedState.accepted_as_lost
    if NeedState.not_published in states:
        return NeedState.not_published
    if NeedState.unknown in states:
        return NeedState.unknown
    return NeedState.published


def _file_state(listing: CoverageListing, day: date, first_day: date) -> NeedState:
    if day < first_day:
        return NeedState.not_published
    state = listing.days.get(day)
    if state is DayState.published:
        return NeedState.published
    if state is DayState.not_published:
        return NeedState.not_published
    return NeedState.unknown


def input_days(
    listing: CoverageListing,
    need: Collection[date],
    lost: Collection[date],
    closing_file: str | None,
    first_day: date,
) -> InputDays:
    """Say which files one input waits for and reads so as to have the needed days.

    `lost` are the listed days of the dataset, `closing_file` is that of its quantity (None for an
    instant) and `first_day` that of the dataset in the registry. With `next_day` the file of the
    day after a needed day closes it: it is waited for, unless that day is listed, when it is read
    only if it is published. It adds no day to the days needed.
    """
    needed = set(need)
    listed = needed.intersection(lost)
    awaited = needed - listed
    closing_listed: set[date] = set()
    if closing_file == "next_day":
        for day in needed - listed:
            after = day + timedelta(days=1)
            (closing_listed if after in lost else awaited).add(after)
    read = awaited | {day for day in closing_listed if _file_state(listing, day, first_day) is NeedState.published}
    return InputDays(
        awaited=tuple(sorted(awaited)),
        read=tuple(sorted(read)),
        listed=tuple(sorted(listed)),
        listed_after=tuple(sorted(closing_listed - needed)),
        state=_combined({_file_state(listing, day, first_day) for day in awaited}),
    )


def product_day_state(inputs: Iterable[InputDays]) -> NeedState:
    """The state of one product day, from what each of its inputs needs for that day."""
    return _combined({needs.state for needs in inputs})
