"""The look-up: the state of each day, what the source took back, waiting times and the claim."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import StoreClaimed, claim_store
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, SourceChanged, append, history
from hydro_fetch.acquisition.source import Found
from hydro_fetch.acquisition.transfer import LocalSource, TransferError
from hydro_fetch.query.span import CoverageListing, DayState

from . import made_up

FIRST = date(2024, 6, 10)
LATER = datetime(2024, 7, 1, tzinfo=UTC)
PUBLISHED, NOT_PUBLISHED, UNANSWERED = DayState.published, DayState.not_published, DayState.unanswered


def day(offset: int) -> date:
    return FIRST + timedelta(days=offset)


class Source(LocalSource):
    """A local source that records the prefixes asked for and fails those in `failing`."""

    def __init__(self, root: Path, failing: tuple[date, ...] = ()) -> None:
        super().__init__(root)
        self.failing = {f"{item.isoformat()}/" for item in failing}
        self.asked: list[str] = []

    def list(self, prefix: str = "", **kwargs):
        self.asked.append(prefix)
        if prefix in self.failing:
            raise TransferError(f"{prefix}: no answer")
        return super().list(prefix, **kwargs)


@pytest.fixture
def registry(tmp_path: Path):
    return made_up.registry(tmp_path / "registry")


def files(root: Path, day_: date, hours: int = 24) -> None:
    folder = root / day_.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    for hour in range(hours):
        (folder / f"{hour:02}.bin").write_bytes(b"data")


def run(tmp_path: Path, registry, source: Source, first: date = FIRST, last: date = FIRST, *, adapter=None, **kwargs):
    return look_up(
        (adapter or made_up.MadeUp)(source),
        first,
        last,
        root=tmp_path / "raw",
        run="one",
        folder=tmp_path / "out",
        registry=registry,
        **{"now": LATER, **kwargs},
    )


def record(tmp_path: Path, *names: str) -> None:
    items = tuple(
        RetrievedFile(name, name, "2024-06-20T00:00:00Z", 4, "a" * 64, "m", (name[:10],), "all", f"files/{name}")
        for name in names
    )
    append(tmp_path / "raw", "made_up", RetrievalRecord("made_up", "made_up-x", 1, "zero", "job", True, None, items), 1)


def test_only_the_unanswered_day_is_unknown_and_both_files_are_saved(tmp_path: Path, registry):
    for offset, hours in ((0, 23), (1, 24), (2, 0), (3, 24)):
        files(tmp_path / "source", day(offset), hours)

    listing, found = run(tmp_path, registry, Source(tmp_path / "source", failing=(day(1),)), FIRST, day(2))

    # A day with some files missing is published, and one more day closes the last.
    assert listing.days == {day(0): PUBLISHED, day(1): UNANSWERED, day(2): NOT_PUBLISHED, day(3): PUBLISHED}
    assert [call for call, _ in found.failed] == [f"{day(1)}/"]
    saved = Found.from_bytes((tmp_path / "out" / "made_up.found.json").read_bytes())
    assert saved == found
    written = json.loads((tmp_path / "out" / "made_up.coverage.json").read_bytes())
    assert CoverageListing.model_validate(written) == listing
    assert [(f.name, list(f.days), f.area, f.mark) for f in saved.files] == [
        (f.name, f.days, f.area, f.mark) for f in listing.files
    ]
    # Nothing was written to the raw store, so no claim was needed.
    assert not (tmp_path / "raw").exists()


def test_a_day_is_published_once_it_is_over_and_its_waiting_time_has_passed(tmp_path: Path, registry):
    files(tmp_path / "source", FIRST)
    due = datetime(2024, 6, 11, 0, 5, tzinfo=UTC)

    before, _ = run(tmp_path, registry, Source(tmp_path / "source"), now=due - timedelta(seconds=1))
    after, _ = run(tmp_path, registry, Source(tmp_path / "source"), now=due)

    assert (before.days[FIRST], after.days[FIRST]) == (NOT_PUBLISHED, PUBLISHED)


def test_days_after_the_last_day_of_a_dataset_are_not_asked_for(tmp_path: Path, registry):
    class Ended(made_up.MadeUp):
        last_day = FIRST

    source = Source(tmp_path / "source")
    files(tmp_path / "source", FIRST)
    files(tmp_path / "source", day(1))

    listing, _ = run(tmp_path, registry, source, adapter=Ended)

    assert source.asked == [f"{FIRST}/"]
    assert listing.days == {FIRST: PUBLISHED, day(1): NOT_PUBLISHED}


def test_a_withdrawal_stops_the_look_up_until_it_is_accepted(tmp_path: Path, registry):
    files(tmp_path / "source", FIRST, 23)
    files(tmp_path / "source", day(1), 0)
    record(tmp_path, f"{FIRST}/23.bin", f"{day(1)}/00.bin")

    # A failed listing takes nothing back.
    listing, _ = run(tmp_path, registry, Source(tmp_path / "source", failing=(FIRST, day(1))))
    assert set(listing.days.values()) == {UNANSWERED}

    with pytest.raises(SourceChanged) as stopped:
        run(tmp_path, registry, Source(tmp_path / "source"))
    assert len(history(tmp_path / "raw", "made_up")) == 1

    listing, _ = run(tmp_path, registry, Source(tmp_path / "source"), accepted=[stopped.value.digest])
    assert listing.days == {FIRST: PUBLISHED, day(1): NOT_PUBLISHED}
    assert [entry.name for entry in history(tmp_path / "raw", "made_up")[1:]] == [
        f"{FIRST}/23.bin",
        f"{day(1)}/00.bin",
    ]


def test_another_run_holding_the_store_stops_only_a_look_up_that_writes(tmp_path: Path, registry):
    files(tmp_path / "source", FIRST, 23)
    claim_store(tmp_path / "raw", "other")

    listing, _ = run(tmp_path, registry, Source(tmp_path / "source"))
    assert listing.days[FIRST] is PUBLISHED

    record(tmp_path, f"{FIRST}/23.bin")
    with pytest.raises(StoreClaimed):
        run(tmp_path, registry, Source(tmp_path / "source"))


def test_a_look_up_that_keeps_replies_empties_only_its_own_folder(tmp_path: Path, registry):
    class Keeping(made_up.MadeUp):
        keeps_replies = True

    replies = tmp_path / "raw" / "runs" / "one" / "replies"
    for path in (replies / "made_up" / "7" / "old.json", replies / "made_up" / "8" / "kept.json", replies / "a.part"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    run(tmp_path, registry, Source(tmp_path / "source"), adapter=Keeping, station="7")

    assert sorted(path.relative_to(replies).as_posix() for path in replies.rglob("*") if path.is_file()) == [
        "made_up/8/kept.json"
    ]
    # The claim taken for the look-up is given back.
    claim_store(tmp_path / "raw", "other")
