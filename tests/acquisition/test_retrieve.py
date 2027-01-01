"""Retrieval of one unit and its deletion: refresh, damage, restart, limits, and the files of a day."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.plan import make_plan
from hydro_fetch.acquisition.records import SourceChanged, history, missing_files
from hydro_fetch.acquisition.retrieve import delete_unit, retrieve_unit
from hydro_fetch.acquisition.source import Found, FoundFile, KeptReply
from hydro_fetch.acquisition.transfer import LocalSource, TransferFailed
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import resolve_request
from tests.query.test_request import entry, fetch, listing, project

from . import made_up

DAY = date(2024, 6, 10)


class Source(LocalSource):
    """A local source that records the names fetched."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.fetched: list[str] = []

    def _attempt(self, listed, part, **kwargs):
        self.fetched.append(listed.name)
        return super()._attempt(listed, part, **kwargs)


def make_unit(root: Path, names: list[str], *, dataset: str = "made_up", name: str = "made_up-20240610") -> dict:
    """Write the named files to the source, where absent, and return their unit of a plan."""
    source = LocalSource(root)
    files = []
    for item in names:
        path = root / item
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(item.encode())
        files.append(FoundFile(item, str(path), (DAY,), "all", source.mark(path), length=path.stat().st_size).to_data())
    return {"unit": name, "dataset": dataset, "files": files, "most_bytes": sum(f["length"] for f in files)}


def run(tmp_path: Path, source: Source, unit: dict, *, run: str = "one", keep: bool = False, **kwargs):
    adapter = made_up.MadeUp(source)
    return retrieve_unit(adapter, unit, root=tmp_path / "raw", run=run, job="job", keep=keep, **kwargs)


NAMES = [f"{DAY}/{hour:02}.bin" for hour in range(10)]


def test_only_what_is_not_held_or_damaged_is_fetched(tmp_path: Path):
    source = Source(tmp_path / "source")
    with claimed(tmp_path / "raw", "one"):
        run(tmp_path, source, make_unit(source.root, NAMES[:9]), keep=True)
    source.fetched.clear()

    with claimed(tmp_path / "raw", "two"):
        record = run(tmp_path, source, make_unit(source.root, NAMES), run="two", keep=True)

    assert source.fetched == NAMES[9:]
    assert [item.name for item in record.files] == NAMES
    assert missing_files(tmp_path / "raw", record) == []

    (tmp_path / "raw" / record.files[3].path).write_bytes(b"damage")
    source.fetched.clear()
    with claimed(tmp_path / "raw", "three"):
        record = run(tmp_path, source, make_unit(source.root, NAMES), run="three", keep=True)
    assert source.fetched == NAMES[3:4]
    assert (tmp_path / "raw" / record.files[3].path).read_bytes() == NAMES[3].encode()


def test_equal_marks_in_two_archives_do_not_serve_each_other(tmp_path: Path):
    source = Source(tmp_path / "source")
    unit = make_unit(source.root, NAMES[:1])
    with claimed(tmp_path / "raw", "one"):
        run(tmp_path, source, unit, keep=True)
        source.fetched.clear()

        class Other(made_up.MadeUp):
            dataset = "other"

        retrieve_unit(
            Other(source), {**unit, "dataset": "other"}, root=tmp_path / "raw", run="one", job="job", keep=True
        )

    assert source.fetched == NAMES[:1]


def test_a_unit_without_the_claim_is_refused(tmp_path: Path):
    source = Source(tmp_path / "source")
    unit = make_unit(source.root, NAMES[:1])
    with pytest.raises(ConfigurationError, match="not claimed"):
        run(tmp_path, source, unit)
    with claimed(tmp_path / "raw", "other"), pytest.raises(ConfigurationError, match="not claimed"):
        run(tmp_path, source, unit)
    assert source.fetched == []


def test_deletion_removes_the_files_and_the_next_run_fetches_again(tmp_path: Path):
    source = Source(tmp_path / "source")
    unit = make_unit(source.root, NAMES[:2])
    reply = tmp_path / "raw" / "runs" / "one" / "replies" / "made_up" / "reply.json"
    reply.parent.mkdir(parents=True)
    reply.write_bytes(b"{}")
    unit["files"].append(
        FoundFile(
            "reply.json",
            "http://example.invalid",
            (DAY,),
            "all",
            None,
            length=2,
            reply=KeptReply(
                "runs/one/replies/made_up/reply.json",
                2,
                "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
                "2024-06-20T00:00:00Z",
            ),
        ).to_data()
    )
    unit["most_bytes"] += 2
    with claimed(tmp_path / "raw", "one"):
        record = run(tmp_path, source, unit)
        assert source.fetched == NAMES[:2]  # the reply is recorded and not sent for again
        # A unit this claim has recorded is kept.
        assert run(tmp_path, source, unit) == record
        delete_unit(unit, root=tmp_path / "raw", run="one")

    assert missing_files(tmp_path / "raw", record) == [*NAMES[:2], "reply.json"]
    assert [path for path in (tmp_path / "raw" / "runs").rglob("*") if path.is_file()] == []
    assert len(history(tmp_path / "raw", "made_up")) == 1
    source.fetched.clear()
    with claimed(tmp_path / "raw", "two"):
        run(tmp_path, source, {**unit, "files": unit["files"][:2]}, run="two")
    assert source.fetched == NAMES[:2]


def test_kept_files_are_not_deleted(tmp_path: Path):
    source = Source(tmp_path / "source")
    unit = make_unit(source.root, NAMES[:1])
    with claimed(tmp_path / "raw", "one"):
        record = run(tmp_path, source, unit, keep=True)
        with pytest.raises(ConfigurationError, match="kept"):
            delete_unit(unit, root=tmp_path / "raw", run="one")
    assert missing_files(tmp_path / "raw", record) == []


def test_a_killed_retrieval_starts_again_from_an_empty_folder(tmp_path: Path):
    source = Source(tmp_path / "source")
    unit = make_unit(source.root, NAMES[:2])
    incoming = tmp_path / "raw" / "runs" / "one" / "incoming" / "made_up" / "made_up-20240610"
    incoming.mkdir(parents=True)
    (incoming / "0123456789abcdef.part").write_bytes(b"x" * 10_000)  # would use up the whole limit

    with claimed(tmp_path / "raw", "one"):
        record = run(tmp_path, source, unit)

    assert source.fetched == NAMES[:2]
    assert missing_files(tmp_path / "raw", record) == []
    assert [path for path in incoming.rglob("*") if path.is_file()] == []


def test_a_unit_takes_no_more_than_its_size_and_a_failure_names_each_file(tmp_path: Path):
    source = Source(tmp_path / "source")
    unit = make_unit(source.root, NAMES[:3])
    with claimed(tmp_path / "raw", "one"):
        with pytest.raises(TransferFailed, match="TooLarge"):
            run(tmp_path, source, {**unit, "most_bytes": unit["most_bytes"] - 1})
        assert history(tmp_path / "raw", "made_up") == []

        (source.root / NAMES[0]).write_bytes(b"changed after the look-up")
        (source.root / NAMES[2]).unlink()
        with pytest.raises(TransferFailed) as failed:
            run(tmp_path, source, unit)

    assert {item.name: item.reason.partition(":")[0] for item in failed.value.lacking} == {
        NAMES[0]: "MarkChanged",
        NAMES[2]: "Refused",
    }


def test_a_changed_file_passes_only_with_its_accepted_list(tmp_path: Path):
    source = Source(tmp_path / "source")
    with claimed(tmp_path / "raw", "one"):
        run(tmp_path, source, make_unit(source.root, NAMES[:1]), keep=True)
    (source.root / NAMES[0]).write_bytes(b"other bytes")
    unit = make_unit(source.root, NAMES[:1])

    with claimed(tmp_path / "raw", "two"), pytest.raises(SourceChanged) as stopped:
        run(tmp_path, source, unit, run="two", keep=True)
    with claimed(tmp_path / "raw", "three"):
        record = run(tmp_path, source, unit, run="three", keep=True, accepted=[stopped.value.digest])

    assert record.files[0].change is not None


def test_one_day_of_pass_2_is_the_48_files_query_counts_as_needed(tmp_path: Path):
    registry = load_registry()
    days = [DAY - timedelta(days=1), DAY, DAY + timedelta(days=1), DAY + timedelta(days=2)]
    found = [FoundFile(f"{day}/{hour:02}", "a", (day,), "all", "m", length=1) for day in days for hour in range(24)]
    looked = listing("mrms_pass2_1hr", first=days[0], last=days[-1], published_to=days[-1]).model_copy(
        update={"files": [{"name": f.name, "days": list(f.days), "area": f.area, "mark": f.mark} for f in found]}
    )
    looked = type(looked).model_validate(looked.model_dump())
    data = fetch(
        time={"first": str(DAY), "last": str(DAY)},
        products={"rain": entry(quantity="rainfall", datasets=["mrms_pass2_1hr"])},
    )
    request = resolve_request(project(tmp_path, data, registry), [looked], registry=registry)

    plan = make_plan(request, [Found("mrms_pass2_1hr", None, tuple(found))], {"rain": [DAY]})

    assert [item["name"] for unit in plan["units"] for item in unit["files"]] == [
        f"{day}/{hour:02}" for day in days[1:3] for hour in range(24)
    ]
