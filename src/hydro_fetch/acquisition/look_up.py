"""Ask a source which files it has for some days, give each day a state and save the result.

The rule for a published day stands here and not in an adapter. A day is unanswered when no call
answered it. It is published when it is answered, holds data, is over and its waiting time has
passed; otherwise it is not published. Days after the last day of a dataset are not asked for.

What the source took back is accepted through the change lists of the retrieval records, which
needs the claim on the raw store. The look-up joins the claim of its run or claims the store for
that act alone. A look-up that keeps no replies and finds nothing taken back needs no claim.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from hydro_fetch.acquisition.claim import Claim, check_name, claimed, join_claim
from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, history, withdraw
from hydro_fetch.acquisition.source import Adapter, Answer, Asked, Found, write_atomic
from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.product.options import Registry, load_registry
from hydro_fetch.query.span import CoverageFile, CoverageListing, DayState

__all__ = ["look_up"]

_DAY = timedelta(days=1)


@contextmanager
def _claim(root: Path, run: str) -> Generator[Claim, None, None]:
    """The open claim of the run, or else a claim for this block alone."""
    held = join_claim(root, run)
    if held is not None:
        yield held
        return
    with claimed(root, run) as claim:
        yield claim


def _recorded(root: Path, dataset: str) -> dict[str, RetrievedFile]:
    """Return the recorded files of the dataset that are not withdrawn, by name."""
    files: dict[str, RetrievedFile] = {}
    for entry in history(root, dataset):
        if isinstance(entry, RetrievalRecord):
            files.update((item.name, item) for item in entry.files)
        else:
            files.pop(entry.name, None)
    return files


def _empty_replies(replies: Path, dataset: str, station: str | None) -> None:
    """Empty the folder of this look-up and remove unfinished files left directly in ``replies``."""
    own = replies / dataset
    if station is not None:
        own /= check_name(station, "station")
    if own.is_dir():
        shutil.rmtree(own)
    own.mkdir(parents=True, exist_ok=True)
    for part in replies.glob("*.part"):
        part.unlink(missing_ok=True)


def look_up(
    adapter: Adapter,
    first: date,
    last: date,
    *,
    root: str | Path,
    run: str,
    folder: str | Path,
    now: datetime,
    station: str | None = None,
    datum: str | None = None,
    rectangle: tuple[float, float, float, float] | None = None,
    accepted: Iterable[str] = (),
    most_bytes: int | None = None,
    clock: Callable[[], datetime] | None = None,
    registry: Registry | None = None,
) -> tuple[CoverageListing, Found]:
    """Look up first to last and write ``{name}.coverage.json`` and ``{name}.found.json`` into ``folder``.

    ``root`` is the raw store, ``now`` the present time and ``accepted`` the digests of the change
    lists the project accepts. When a quantity of the dataset is closed by the file of the next day,
    one more day is looked up. A withdrawal that is not accepted raises ``SourceChanged`` and saves
    nothing.
    """
    if first > last:
        raise ConfigurationError([Problem("time", "the first day is after the last", (first, last))])
    if now.tzinfo is None:
        raise ValueError("the present time must carry a time zone")
    registry = registry or load_registry()
    root = Path(root)
    dataset = adapter.dataset
    if any(quantity.closing_file == "next_day" for quantity in registry.datasets[dataset].quantities.values()):
        last += _DAY
    span = [first + _DAY * step for step in range((last - first).days + 1)]
    asked = tuple(day for day in span if adapter.last_day is None or day <= adapter.last_day)
    accepted = tuple(accepted)

    def ask(replies: Path | None) -> Answer:
        return adapter.look_up(
            Asked(
                days=asked,
                station=station,
                datum=datum,
                rectangle=rectangle,
                recorded=_recorded(root, dataset),
                replies=replies,
                most_bytes=most_bytes,
                clock=clock or (lambda: datetime.now(UTC)),
            )
        )

    answer = Answer()
    if asked and adapter.keeps_replies:
        with _claim(root, run) as claim:
            replies = root / "runs" / claim.run / "replies"
            _empty_replies(replies, dataset, station)
            answer = ask(replies)
            if answer.withdrawn:
                withdraw(claim, dataset, answer.withdrawn, accepted)
    elif asked:
        answer = ask(None)
        if answer.withdrawn:
            with _claim(root, run) as claim:
                withdraw(claim, dataset, answer.withdrawn, accepted)

    def state(day: date) -> DayState:
        if adapter.last_day is not None and day > adapter.last_day:
            return DayState.not_published
        if day not in answer.answered:
            return DayState.unanswered
        due = datetime.combine(day + _DAY, time(), UTC) + adapter.waiting
        return DayState.published if day in answer.holds and now >= due else DayState.not_published

    files = tuple(sorted(answer.files, key=lambda item: item.name))
    listing = CoverageListing(
        dataset=dataset,
        station=station,
        first=first,
        last=last,
        looked_up_at=now,
        days={day: state(day) for day in span},
        files=[CoverageFile(name=f.name, days=list(f.days), area=f.area, mark=f.mark) for f in files],
    )
    found = Found(dataset=dataset, station=station, files=files, failed=answer.failed, facts=answer.facts)
    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    name = dataset if station is None else f"{dataset}-{check_name(station, 'station')}"
    write_atomic(target / f"{name}.found.json", found.to_bytes())
    write_atomic(target / f"{name}.coverage.json", canonical_bytes(listing.model_dump(mode="json")))
    return listing, found
