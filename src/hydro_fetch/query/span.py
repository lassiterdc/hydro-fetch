"""The form of a coverage listing and the sorting of a span into day states.

A coverage listing states, for one dataset and one look-up, the run of UTC days that was asked for,
what the source said about each of those days, and the files it listed. A day the listing did not
look up, and a day it looked up without an answer, is unknown to the caller.
"""

from __future__ import annotations

from datetime import date, timedelta
from enum import StrEnum
from typing import Any, Self

from pydantic import AwareDatetime, BaseModel, Field, model_validator

__all__ = ["CoverageFile", "CoverageListing", "DayState", "days_of"]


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
