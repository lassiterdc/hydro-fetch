"""Where common code and the adapters of the sources meet.

An adapter states the facts of one dataset and answers two questions: which files its source has
for some days (``look_up``), and which of them a request needs (``needed``). Everything else exists
once, outside the adapters. The modules under ``acquisition/sources`` are found by scanning the
folder, and each names its adapter classes in ``ADAPTERS``.

Nothing beyond the standard library and the registry is imported at load time. The transfer is
imported by an adapter when it first makes its source.
"""

from __future__ import annotations

import importlib
import json
import os
import pkgutil
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from hydro_fetch.acquisition import sources
from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.product.options import Registry, load_registry

__all__ = [
    "Adapter",
    "Answer",
    "Asked",
    "Found",
    "FoundFile",
    "KeptReply",
    "adapter_for",
    "adapters",
    "write_atomic",
]

_SCHEMA = 1

# A folder of stored files that stand in for every source, or None. Only ``Adapter.source`` reads it.
stored_files: Path | None = None


@dataclass(frozen=True)
class KeptReply:
    """A reply a look-up kept in the raw store: its path relative to the store root and its facts."""

    path: str
    length: int
    sha256: str
    retrieved_at: str


@dataclass(frozen=True)
class FoundFile:
    """One file a source has: the facts of the coverage listing and what ``query`` has no place for.

    ``length`` is the listed length, and ``most_bytes`` the upper bound of a source that states only
    a rounded size.
    """

    name: str
    address: str
    days: tuple[date, ...]
    area: str
    mark: str | None
    length: int | None = None
    most_bytes: int | None = None
    reply: KeptReply | None = None

    def to_data(self) -> dict[str, Any]:
        """Return the file as plain data."""
        reply = self.reply
        return {
            "name": self.name,
            "address": self.address,
            "days": [day.isoformat() for day in self.days],
            "area": self.area,
            "mark": self.mark,
            "length": self.length,
            "most_bytes": self.most_bytes,
            "reply": None
            if reply is None
            else {
                "path": reply.path,
                "length": reply.length,
                "sha256": reply.sha256,
                "retrieved_at": reply.retrieved_at,
            },
        }

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> FoundFile:
        """Read back what :meth:`to_data` returned."""
        reply = data["reply"]
        return cls(
            name=data["name"],
            address=data["address"],
            days=tuple(date.fromisoformat(day) for day in data["days"]),
            area=data["area"],
            mark=data["mark"],
            length=data["length"],
            most_bytes=data["most_bytes"],
            reply=None if reply is None else KeptReply(**reply),
        )


@dataclass(frozen=True)
class Asked:
    """What a look-up asks an adapter.

    ``recorded`` holds the recorded files of the dataset that are not withdrawn, by name.
    ``replies`` is the folder of the run's kept replies and ``most_bytes`` the limit of all of them;
    both are for an adapter that keeps replies.
    """

    days: tuple[date, ...]
    station: str | None
    datum: str | None
    rectangle: tuple[float, float, float, float] | None
    recorded: Mapping[str, Any]
    replies: Path | None
    most_bytes: int | None
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class Answer:
    """What an adapter found.

    ``answered`` are the days the source answered and ``holds`` the days it holds data for.
    ``withdrawn`` names each recorded file that lies inside what was asked and that a complete
    answer no longer holds; a failed call names none. ``failed`` holds each failed call with its
    reason. ``facts`` is plain data that is saved and handed back to ``needed``.
    """

    files: tuple[FoundFile, ...] = ()
    answered: frozenset[date] = frozenset()
    holds: frozenset[date] = frozenset()
    withdrawn: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()
    facts: Any = None


@dataclass(frozen=True)
class Found:
    """The saved result of one look-up of a dataset and station: what ``needed`` and the plan read."""

    dataset: str
    station: str | None
    files: tuple[FoundFile, ...]
    failed: tuple[tuple[str, str], ...] = ()
    facts: Any = None

    def to_bytes(self) -> bytes:
        """Return the result of the look-up as canonical JSON."""
        return canonical_bytes(
            {
                "schema": _SCHEMA,
                "dataset": self.dataset,
                "station": self.station,
                "files": [item.to_data() for item in self.files],
                "failed": [list(item) for item in self.failed],
                "facts": self.facts,
            }
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> Found:
        """Read back what :meth:`to_bytes` returned."""
        document = json.loads(data)
        if document["schema"] != _SCHEMA:
            raise ValueError(f"unknown schema of found files: {document['schema']!r}")
        return cls(
            dataset=document["dataset"],
            station=document["station"],
            files=tuple(FoundFile.from_data(item) for item in document["files"]),
            failed=tuple((call, reason) for call, reason in document["failed"]),
            facts=document["facts"],
        )


class Adapter(ABC):
    """One source of one dataset."""

    dataset: ClassVar[str]
    waiting: ClassVar[timedelta] = timedelta()
    """Time after the end of a day before it counts as published."""
    last_day: ClassVar[date | None] = None
    keeps_replies: ClassVar[bool] = False
    """Whether its look-up writes to the raw store."""
    useful_requests: ClassVar[int] = 1
    """Transfers at once that are useful for one unit."""

    def __init__(self, source: Any = None) -> None:
        self._source = source

    def source(self) -> Any:
        """Return the S3, web or local source, made on first use unless one was handed in."""
        if self._source is None:
            if stored_files is None:
                self._source = self.make_source()
            else:
                from hydro_fetch.acquisition.transfer import StoredSource

                self._source = StoredSource(stored_files)
        return self._source

    @abstractmethod
    def make_source(self) -> Any:
        """Make the source; the transfer is imported here."""

    @abstractmethod
    def look_up(self, asked: Asked) -> Answer:
        """Say what the source has of the days asked for."""

    def needed(self, reads: Any, found: Found) -> set[str]:
        """Return the names of the files a request needs: every listed file that holds a day to read.

        ``reads`` is one value of ``Request.reads``, with its ``days`` and ``region``.
        """
        days = set(reads.days)
        return {item.name for item in found.files if days.intersection(item.days)}

    @abstractmethod
    def unit_of(self, file: FoundFile) -> str:
        """Name the unit of a file: letters, digits, hyphen and underscore, beginning with the dataset."""


def adapters() -> dict[str, type[Adapter]]:
    """Return the adapter class of each dataset; two adapters for one dataset are refused."""
    found: dict[str, tuple[str, type[Adapter]]] = {}
    for info in pkgutil.iter_modules(sources.__path__, f"{sources.__name__}."):
        for adapter in getattr(importlib.import_module(info.name), "ADAPTERS", ()):
            if adapter.dataset in found:
                raise ConfigurationError(
                    [
                        Problem(
                            "adapters",
                            f"two adapters for one dataset, in {found[adapter.dataset][0]} and {info.name}",
                            adapter.dataset,
                        )
                    ]
                )
            found[adapter.dataset] = (info.name, adapter)
    return {dataset: adapter for dataset, (_, adapter) in found.items()}


def adapter_for(dataset: str, *, registry: Registry | None = None, source: Any = None) -> Adapter:
    """Return the adapter of a supported dataset. No source is made for a refused one."""
    registry = registry or load_registry()
    entry = registry.datasets.get(dataset)
    if entry is None or entry.state != "supported":
        state = "not in the registry" if entry is None else f"in state {entry.state}"
        raise ConfigurationError([Problem("dataset", f"the dataset is {state}, not supported", dataset)])
    adapter = adapters().get(dataset)
    if adapter is None:
        raise ConfigurationError([Problem("dataset", "no adapter serves the dataset", dataset)])
    return adapter(source)


def write_atomic(path: str | Path, data: bytes) -> None:
    """Write under a temporary name and rename it, so a partial file is never read."""
    target = Path(path)
    temporary = target.with_name(f"{target.name}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
