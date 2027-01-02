"""Retrieve one unit of a plan into the raw store, and delete it again.

Both acts join the claim of their run and refuse without one. A retrieval takes the replies of the
look-up and the files the store still holds, fetches the others, and publishes the unit, which
writes its record last. A run that was killed in between starts the unit again from an empty
incoming folder.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hydro_fetch.acquisition.claim import Claim, join_claim
from hydro_fetch.acquisition.records import (
    RetrievalRecord,
    RetrievedFile,
    clear_unit,
    file_path,
    held_files,
    is_intact,
    newest_record,
    publish_unit,
)
from hydro_fetch.acquisition.source import Adapter, FoundFile
from hydro_fetch.acquisition.transfer import Listed, Repetition, StoredSource, fetch_files
from hydro_fetch.failures import ConfigurationError, Problem, RetrievalError

__all__ = ["delete_unit", "retrieve_unit"]

_REPETITION = Repetition()


def _claim_of(root: str | Path, run: str) -> Claim:
    claim = join_claim(root, run)
    if claim is None:
        raise ConfigurationError([Problem("raw_store", f"the raw store is not claimed by run {run!r}", str(root))])
    return claim


def retrieve_unit(
    adapter: Adapter,
    unit: Mapping[str, Any],
    *,
    root: str | Path,
    run: str,
    job: str,
    keep: bool,
    accepted: Iterable[str] = (),
    simultaneous: int = 1,
    repetition: Repetition = _REPETITION,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RetrievalRecord:
    """Retrieve one unit of a plan and return its record.

    A unit this claim has already recorded is returned as it is. The files fetched take no more
    than the ``most_bytes`` of the unit, less what the replies and the held files take of it.
    ``TransferFailed`` names every file that could not be fetched, and then nothing is recorded. A
    kept reply that is gone or changed since the look-up fails the retrieval in the same way.
    """
    claim = _claim_of(root, run)
    dataset, name = unit["dataset"], unit["unit"]
    if dataset != adapter.dataset:
        raise ValueError(f"the unit {name!r} is of {dataset}, not of {adapter.dataset}")
    newest = newest_record(claim.root, dataset, name)
    if newest is not None and newest.claim == claim.number:
        return newest

    files = [FoundFile.from_data(item) for item in unit["files"]]
    folder = clear_unit(claim, dataset, name, [item.name for item in files])
    held = held_files(claim.root, dataset, {item.name: item.mark for item in files if item.reply is None})

    # A later look-up may have removed a kept reply or written it again under the same name.
    stale = [
        item.name
        for item in files
        if item.reply is not None
        and not is_intact(file_path(claim.root, item.reply.path), item.reply.length, item.reply.sha256)
    ]
    if stale:
        raise RetrievalError(
            f"{dataset}: the kept replies are gone or changed since the look-up; look up again: {', '.join(stale)}"
        )

    items: dict[str, RetrievedFile] = {}
    wanted: dict[str, FoundFile] = {}
    for item in files:
        days = tuple(day.isoformat() for day in item.days)
        if item.reply is not None:
            reply = item.reply
            items[item.name] = RetrievedFile(
                item.name,
                item.address,
                reply.retrieved_at,
                reply.length,
                reply.sha256,
                item.mark,
                days,
                item.area,
                reply.path,
            )
        elif item.name in held:
            items[item.name] = replace(held[item.name], address=item.address, days=days, area=item.area, change=None)
        else:
            wanted[item.name] = item

    if wanted:
        fetched = fetch_files(
            adapter.source(),
            [Listed(item.name, item.address, item.mark, item.length) for item in wanted.values()],
            folder,
            repetition=repetition,
            simultaneous=simultaneous,
            most_bytes=unit["most_bytes"] - sum(item.length for item in items.values()),
            sleep=sleep,
            clock=clock,
        )
        for got in fetched:
            item = wanted[got.name]
            items[got.name] = RetrievedFile(
                got.name,
                got.address,
                got.retrieved_at,
                got.length,
                got.sha256,
                got.mark,
                tuple(day.isoformat() for day in item.days),
                item.area,
                Path(got.path).relative_to(claim.root).as_posix(),
            )

    recorded = [items[item.name] for item in files]
    if isinstance(adapter.source(), StoredSource):
        recorded = [replace(item, address=f"stored-files:{item.address}") for item in recorded]
    return publish_unit(claim, dataset, name, recorded, job=job, keep=keep, accepted=accepted)


def delete_unit(unit: Mapping[str, Any], *, root: str | Path, run: str) -> None:
    """Remove the raw files of a unit from the folder of ``run``; its records stay.

    What goes: the files of the newest record that stand below ``runs/{run}``, what stands in the
    unit's incoming folder, and the kept replies the unit of the plan names. A record whose files
    are kept is refused, and then nothing is removed.
    """
    claim = _claim_of(root, run)
    dataset, name = unit["dataset"], unit["unit"]
    record = newest_record(claim.root, dataset, name)
    if record is not None and record.kept:
        raise ConfigurationError([Problem("unit", "the files of the unit are kept and are not deleted", name)])
    own = Path("runs", claim.run)
    paths = [item.path for item in record.files] if record is not None else []
    paths += [item["reply"]["path"] for item in unit["files"] if item["reply"] is not None]
    for relative in paths:
        if Path(relative).is_relative_to(own):
            file_path(claim.root, relative).unlink(missing_ok=True)
    incoming = claim.root / own / "incoming" / dataset / name
    if incoming.is_dir():
        shutil.rmtree(incoming)
