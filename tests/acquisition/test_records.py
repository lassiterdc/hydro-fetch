"""Publishing units, the comparison of files with the record, lists of changes, withdrawals and held files."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
from dataclasses import asdict
from pathlib import Path

import pytest

import hydro_fetch.acquisition.records as records
from hydro_fetch.acquisition.claim import (
    ClaimEndedError,
    claim_store,
    give_back,
    state_ended,
)
from hydro_fetch.acquisition.records import (
    WITHDRAWN,
    Change,
    ChangeList,
    ChangeListError,
    RetrievalRecord,
    RetrievedFile,
    SourceChanged,
    StateChange,
    UnitPublished,
    clear_unit,
    compare,
    current_state,
    current_states,
    held,
    history,
    newest_record,
    publish_unit,
    read_change_list,
    remove_run_files,
    withdraw,
)
from hydro_fetch.failures import RetrievalError

REPO_SRC = Path(records.__file__).resolve().parents[2]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def place(root: Path, run: str, name: str, data: bytes, **overrides) -> RetrievedFile:
    """Write bytes into ``path`` (by default the run's incoming folder) and return its RetrievedFile."""
    rel = overrides.pop("path", f"runs/{run}/incoming/{name}")
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    values = {
        "name": name,
        "address": f"https://example.invalid/{name}",
        "retrieved_at": "2026-12-29T20:00:00Z",
        "length": len(data),
        "sha256": sha(data),
        "mark": '"m1"',
        "days": ("2026-12-29",),
        "area": "conus",
        "path": rel,
        "change": None,
    }
    values.update(overrides)
    return RetrievedFile(**values)


def publish_file(
    root: Path,
    run: str,
    archive: str,
    unit: str,
    name: str,
    data: bytes,
    *,
    accepted=(),
    keep: bool = True,
    mark: str | None = '"m1"',
    job: str = "j1",
    rel: str | None = None,
) -> RetrievalRecord:
    """Place one file in an incoming folder, publish it under a fresh claim, and give the claim back."""
    claim = claim_store(root, run)
    try:
        item = place(root, run, name, data, mark=mark, path=rel or f"runs/{run}/incoming/{name}")
        return publish_unit(claim, archive, unit, [item], job=job, keep=keep, accepted=accepted)
    finally:
        give_back(claim)


def write_list(root: Path, changes: ChangeList) -> str:
    """Write a hand-made list of changes under changes/{digest}.json and return its digest."""
    data = json.dumps(
        {
            "archive": changes.archive,
            "claim": changes.claim,
            "changes": [
                {"name": item.name, "number": item.number, "before": item.before, "after": item.after}
                for item in changes.changes
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    path = root / "changes" / f"{digest}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest


def test_publish_moves_files_and_appends_the_record_last(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    first = place(root, "run-1", "a.grib2", b"alpha")
    second = place(root, "run-1", "b.grib2", b"bravo")
    record = publish_unit(claim, "mrms", "u1", [first, second], job="j1", keep=True)
    assert record.claim == claim.number
    assert record.run == "run-1"
    assert record.job == "j1"
    assert record.kept is True
    assert record.previous is None
    assert newest_record(root, "mrms", "u1") == record
    assert history(root, "mrms") == [record]
    for item in record.files:
        assert item.path == f"files/{item.sha256[:2]}/{item.sha256}-{item.name}"
        assert (root / item.path).read_bytes() in (b"alpha", b"bravo")
        assert item.change is None
    assert not (root / first.path).exists()
    assert not (root / second.path).exists()


def test_publish_keeps_intact_final_files_and_replaces_damaged_ones(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    first = place(root, "run-1", "a.grib2", b"alpha")
    record = publish_unit(claim, "mrms", "u1", [first], job="j1", keep=True)
    final = root / record.files[0].path

    again = place(root, "run-1", "a.grib2", b"alpha", path="runs/run-1/incoming/again/a.grib2")
    publish_unit(claim, "mrms", "u2", [again], job="j1", keep=True)
    assert not (root / again.path).exists()
    assert final.read_bytes() == b"alpha"

    final.write_bytes(b"xxxxx")
    good = place(root, "run-1", "a.grib2", b"alpha", path="runs/run-1/incoming/good/a.grib2")
    publish_unit(claim, "mrms", "u3", [good], job="j1", keep=True)
    assert final.read_bytes() == b"alpha"
    assert not (root / good.path).exists()


def test_second_record_for_one_unit_under_one_claim_is_refused(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    first = place(root, "run-1", "a.grib2", b"alpha")
    publish_unit(claim, "mrms", "u1", [first], job="j1", keep=True)
    again = place(root, "run-1", "a.grib2", b"alpha", path="runs/run-1/incoming/again/a.grib2")
    with pytest.raises(UnitPublished):
        publish_unit(claim, "mrms", "u1", [again], job="j1", keep=True)
    assert len(history(root, "mrms")) == 1
    assert (root / again.path).exists()


def test_previous_names_the_earlier_record_of_the_unit(tmp_path):
    root = tmp_path / "store"
    first_claim = claim_store(root, "run-1")
    first = publish_unit(first_claim, "mrms", "u1", [place(root, "run-1", "a.grib2", b"alpha")], job="j1", keep=True)
    give_back(first_claim)
    second_claim = claim_store(root, "run-2")
    second = publish_unit(second_claim, "mrms", "u1", [place(root, "run-2", "a.grib2", b"alpha")], job="j2", keep=True)
    assert first.previous is None
    assert second.previous == 1
    assert newest_record(root, "mrms", "u1") == second


def test_changed_digest_writes_a_list_and_writes_no_record(tmp_path):
    root = tmp_path / "store"
    c1 = claim_store(root, "run-1")
    first = publish_unit(c1, "mrms", "u1", [place(root, "run-1", "a.grib2", b"alpha")], job="j1", keep=True)
    give_back(c1)

    claim = claim_store(root, "run-2")
    later = place(root, "run-2", "a.grib2", b"bravo")
    with pytest.raises(SourceChanged) as info:
        publish_unit(claim, "mrms", "u2", [later], job="j2", keep=True)
    exc = info.value
    assert len(exc.digest) == 64
    assert exc.path == root / "changes" / f"{exc.digest}.json"
    assert hashlib.sha256(exc.path.read_bytes()).hexdigest() == exc.digest
    listing = read_change_list(root, exc.digest)
    assert listing.archive == "mrms"
    assert listing.claim == claim.number
    assert listing.changes == (
        StateChange(
            name="a.grib2",
            number=1,
            before=first.files[0].sha256,
            after=sha(b"bravo"),
        ),
    )
    assert history(root, "mrms") == [first]
    assert (root / later.path).exists()


def test_accepted_change_publishes_and_the_earlier_record_keeps_its_bytes(tmp_path):
    root = tmp_path / "store"
    first = publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    with pytest.raises(SourceChanged) as info:
        publish_file(root, "r2", "mrms", "u2", "a.grib2", b"bravo")
    accepted = info.value.digest
    changed = publish_file(root, "r3", "mrms", "u2", "a.grib2", b"bravo", accepted=[accepted])
    assert changed.previous is None
    item = changed.files[0]
    assert item.sha256 == sha(b"bravo")
    assert item.change == Change(number=1, list=accepted)
    old = first.files[0]
    assert (root / old.path).read_bytes() == b"alpha"
    assert (root / item.path).read_bytes() == b"bravo"
    assert newest_record(root, "mrms", "u1") == first
    assert history(root, "mrms") == [first, changed]


def test_only_the_named_transition_passes_and_three_refusals(tmp_path):
    root = tmp_path / "store"
    first = publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    a_state = first.files[0].sha256
    b_state = sha(b"bravo")
    c_state = sha(b"charlie")

    with pytest.raises(SourceChanged) as info:
        publish_file(root, "r2", "mrms", "u2", "a.grib2", b"bravo")
    list_ab = info.value.digest
    assert read_change_list(root, list_ab).changes == (StateChange("a.grib2", 1, a_state, b_state),)

    second = publish_file(root, "r3", "mrms", "u2", "a.grib2", b"bravo", accepted=[list_ab])
    assert second.files[0].sha256 == b_state

    third = publish_file(root, "r4", "mrms", "u3", "a.grib2", b"bravo")
    assert third.files[0].change is None
    assert current_state(root, "mrms", "a.grib2") == (3, b_state)

    # a list made for another earlier record leaves B -> A refused
    with pytest.raises(SourceChanged) as back:
        publish_file(root, "r5", "mrms", "u4", "a.grib2", b"alpha", accepted=[list_ab])
    assert read_change_list(root, back.value.digest).changes == (StateChange("a.grib2", 3, b_state, a_state),)

    # a third digest stops the run and gives a new list
    with pytest.raises(SourceChanged) as third_digest:
        publish_file(root, "r6", "mrms", "u5", "a.grib2", b"charlie", accepted=[list_ab])
    assert read_change_list(root, third_digest.value.digest).changes == (StateChange("a.grib2", 3, b_state, c_state),)

    # a list naming another entry number does not pass
    wrong_number = write_list(root, ChangeList("mrms", 1, (StateChange("a.grib2", 2, b_state, c_state),)))
    with pytest.raises(SourceChanged) as numbered:
        publish_file(root, "r7", "mrms", "u6", "a.grib2", b"charlie", accepted=[wrong_number])
    assert read_change_list(root, numbered.value.digest).changes == (StateChange("a.grib2", 3, b_state, c_state),)

    # a list naming another archive does not pass
    other_archive = write_list(root, ChangeList("aorc", 1, (StateChange("a.grib2", 3, b_state, c_state),)))
    with pytest.raises(SourceChanged) as archived:
        publish_file(root, "r8", "mrms", "u7", "a.grib2", b"charlie", accepted=[other_archive])
    assert read_change_list(root, archived.value.digest).changes == (StateChange("a.grib2", 3, b_state, c_state),)

    assert len(history(root, "mrms")) == 3


def test_a_changed_file_beside_the_list_is_refused(tmp_path):
    root = tmp_path / "store"
    publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    publish_file(root, "r2", "mrms", "u1b", "b.grib2", b"bravo")
    with pytest.raises(SourceChanged) as info:
        publish_file(root, "r3", "mrms", "u2", "a.grib2", b"alpha2")
    list_a = info.value.digest
    assert [item.name for item in read_change_list(root, list_a).changes] == ["a.grib2"]

    claim = claim_store(root, "r4")
    a_item = place(root, "r4", "a.grib2", b"alpha2")
    b_item = place(root, "r4", "b.grib2", b"bravo2")
    with pytest.raises(SourceChanged) as beside:
        publish_unit(claim, "mrms", "u3", [a_item, b_item], job="j", keep=True, accepted=[list_a])
    changes = {item.name: item for item in read_change_list(root, beside.value.digest).changes}
    assert set(changes) == {"a.grib2", "b.grib2"}
    assert changes["b.grib2"] == StateChange("b.grib2", 2, sha(b"bravo"), sha(b"bravo2"))
    assert len(history(root, "mrms")) == 2


def test_an_accepted_digest_with_no_list_is_refused(tmp_path):
    root = tmp_path / "store"
    publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    missing = "f" * 64
    with pytest.raises(ChangeListError):
        publish_file(root, "r2", "mrms", "u2", "a.grib2", b"alpha", accepted=[missing])
    with pytest.raises(ChangeListError):
        publish_file(root, "r3", "mrms", "u3", "a.grib2", b"bravo", accepted=[missing])
    assert len(history(root, "mrms")) == 1


def test_a_damaged_or_malformed_change_list_is_refused(tmp_path):
    root = tmp_path / "store"
    digest = "a" * 64
    path = root / "changes" / f"{digest}.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ChangeListError):
        read_change_list(root, digest)

    good = json.dumps({"archive": "mrms", "claim": 1, "changes": []}, sort_keys=True, separators=(",", ":"))
    path.write_text(good, encoding="utf-8")
    with pytest.raises(ChangeListError):
        read_change_list(root, digest)

    malformed = b'{"archive":"mrms"}'
    malformed_digest = hashlib.sha256(malformed).hexdigest()
    (root / "changes" / f"{malformed_digest}.json").write_bytes(malformed)
    with pytest.raises(ChangeListError):
        read_change_list(root, malformed_digest)

    with pytest.raises(ChangeListError):
        read_change_list(root, "../outside")


def test_a_list_written_under_the_same_claim_does_not_pass(tmp_path):
    root = tmp_path / "store"
    publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    claim = claim_store(root, "r2")
    item = place(root, "r2", "a.grib2", b"bravo")
    with pytest.raises(SourceChanged) as info:
        publish_unit(claim, "mrms", "u2", [item], job="j", keep=True)
    digest = info.value.digest
    assert read_change_list(root, digest).claim == claim.number

    with pytest.raises(SourceChanged) as again:
        publish_unit(claim, "mrms", "u2", [item], job="j", keep=True, accepted=[digest])
    assert again.value.digest == digest
    assert len(history(root, "mrms")) == 1
    give_back(claim)

    claim3 = claim_store(root, "r3")
    item3 = place(root, "r3", "a.grib2", b"bravo")
    record = publish_unit(claim3, "mrms", "u2", [item3], job="j", keep=True, accepted=[digest])
    assert record.files[0].change == Change(number=1, list=digest)


def test_withdraw_requires_acceptance_and_a_return_after_withdrawal_is_a_transition(tmp_path):
    root = tmp_path / "store"
    first = publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    a_state = first.files[0].sha256

    claim = claim_store(root, "r2")
    with pytest.raises(SourceChanged) as info:
        withdraw(claim, "mrms", ["a.grib2", "never.grib2"])
    digest = info.value.digest
    listing = read_change_list(root, digest)
    assert listing.archive == "mrms"
    assert listing.claim == claim.number
    assert listing.changes == (StateChange("a.grib2", 1, a_state, WITHDRAWN),)
    assert history(root, "mrms") == [first]
    assert current_state(root, "mrms", "a.grib2") == (1, a_state)
    give_back(claim)

    claim3 = claim_store(root, "r3")
    assert withdraw(claim3, "mrms", ["never.grib2"], [digest]) == []
    written = withdraw(claim3, "mrms", ["a.grib2"], [digest])
    assert len(written) == 1
    withdrawal = written[0]
    assert withdrawal.name == "a.grib2"
    assert withdrawal.previous == 1
    assert withdrawal.state == a_state
    assert withdrawal.list == digest
    assert withdrawal.claim == claim3.number
    assert withdrawal.run == "r3"
    assert history(root, "mrms") == [first, withdrawal]
    assert current_state(root, "mrms", "a.grib2") == (2, WITHDRAWN)
    assert held(root, "mrms", "a.grib2", '"m1"') is None

    assert withdraw(claim3, "mrms", ["a.grib2"], [digest]) == []
    assert len(history(root, "mrms")) == 2

    # the accepted withdrawal does not stop the next unit that brings another file
    other = place(root, "r3", "b.grib2", b"bravo")
    publish_unit(claim3, "mrms", "u2", [other], job="j", keep=True)
    give_back(claim3)

    # a file that comes back is a transition from withdrawn
    with pytest.raises(SourceChanged) as back:
        publish_file(root, "r4", "mrms", "u3", "a.grib2", b"alpha")
    list_back = read_change_list(root, back.value.digest)
    assert list_back.changes == (StateChange("a.grib2", 2, WITHDRAWN, a_state),)
    returned = publish_file(root, "r5", "mrms", "u4", "a.grib2", b"alpha", accepted=[back.value.digest])
    assert returned.files[0].change == Change(number=2, list=back.value.digest)


def test_held_needs_the_recorded_mark_the_same_archive_and_intact_bytes(tmp_path):
    root = tmp_path / "store"
    record = publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha", mark='"m1"')
    item = record.files[0]
    assert held(root, "mrms", "a.grib2", '"m1"') == item
    assert held(root, "mrms", "a.grib2", '"other"') is None
    assert held(root, "mrms", "a.grib2", None) is None
    assert held(root, "mrms", "missing.grib2", '"m1"') is None

    publish_file(root, "r2", "aorc", "u1", "c.grib2", b"charlie", mark='"m1"')
    assert held(root, "aorc", "c.grib2", '"m1"') is not None
    assert held(root, "mrms", "c.grib2", '"m1"') is None

    path = root / item.path
    path.write_bytes(b"xxxxx")
    assert held(root, "mrms", "a.grib2", '"m1"') is None
    path.unlink()
    assert held(root, "mrms", "a.grib2", '"m1"') is None

    publish_file(root, "r3", "mrms", "u2", "b.grib2", b"bravo", mark=None)
    assert held(root, "mrms", "b.grib2", None) is None
    assert held(root, "mrms", "b.grib2", '"m1"') is None


def test_comparison_uses_records_after_the_raw_file_is_deleted(tmp_path):
    root = tmp_path / "store"
    first = publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    (root / first.files[0].path).unlink()
    same = publish_file(root, "r2", "mrms", "u2", "a.grib2", b"alpha")
    assert same.files[0].change is None
    (root / same.files[0].path).unlink()
    with pytest.raises(SourceChanged) as info:
        publish_file(root, "r3", "mrms", "u3", "a.grib2", b"bravo")
    assert read_change_list(root, info.value.digest).changes == (
        StateChange("a.grib2", 2, sha(b"alpha"), sha(b"bravo")),
    )


def test_current_state_is_the_highest_entry_naming_the_file(tmp_path):
    root = tmp_path / "store"
    publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    publish_file(root, "r2", "mrms", "u2", "a.grib2", b"alpha")
    assert current_state(root, "mrms", "a.grib2") == (2, sha(b"alpha"))
    assert current_states(root, "mrms") == {"a.grib2": (2, sha(b"alpha"))}
    assert current_state(root, "mrms", "missing.grib2") is None


def test_two_units_sharing_a_file_are_compared_by_that_file(tmp_path):
    root = tmp_path / "store"
    first = publish_file(root, "r1", "mrms", "u1", "shared.grib2", b"alpha")
    shared = first.files[0].sha256
    claim = claim_store(root, "r2")
    shared_item = place(root, "r2", "shared.grib2", b"alpha")
    own = place(root, "r2", "own.grib2", b"own")
    record = publish_unit(claim, "mrms", "u2", [shared_item, own], job="j", keep=True)
    assert [item.change for item in record.files] == [None, None]
    with pytest.raises(SourceChanged) as info:
        other = place(root, "r2", "shared.grib2", b"other", path="runs/r2/incoming/j2/shared.grib2")
        publish_unit(claim, "mrms", "u3", [other], job="j", keep=True)
    # the second unit also named the shared file, so its record is the entry compared with
    change = read_change_list(root, info.value.digest).changes[0]
    assert change == StateChange("shared.grib2", 2, shared, sha(b"other"))


def test_remove_run_files_removes_only_its_own_run_folder(tmp_path):
    root = tmp_path / "store"
    claim_a = claim_store(root, "run-a")
    kept = place(root, "run-a", "kept.grib2", b"kept")
    kept_record = publish_unit(claim_a, "mrms", "u-kept", [kept], job="j", keep=True)
    give_back(claim_a)

    claim_b = claim_store(root, "run-b")
    other = place(root, "run-b", "other.grib2", b"other")
    other_record = publish_unit(claim_b, "mrms", "u-other", [other], job="j", keep=False)
    assert other_record.files[0].path == f"runs/run-b/files/{sha(b'other')}-other.grib2"
    assert (root / other_record.files[0].path).read_bytes() == b"other"
    give_back(claim_b)

    claim_a2 = claim_store(root, "run-a")
    leftover = root / "runs" / "run-a" / "incoming" / "left.grib2"
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_bytes(b"left")
    remove_run_files(claim_a2)
    assert not (root / "runs" / "run-a").exists()
    assert (root / other_record.files[0].path).read_bytes() == b"other"
    assert (root / kept_record.files[0].path).read_bytes() == b"kept"
    assert newest_record(root, "mrms", "u-other") == other_record
    remove_run_files(claim_a2)
    give_back(claim_a2)
    with pytest.raises(ClaimEndedError):
        remove_run_files(claim_a2)


def test_compare_returns_the_transitions_and_an_ended_claim_is_refused(tmp_path):
    root = tmp_path / "store"
    first = publish_file(root, "r1", "mrms", "u1", "a.grib2", b"alpha")
    ended = claim_store(root, "r2")
    give_back(ended)
    later = place(root, "r2", "a.grib2", b"bravo")
    with pytest.raises(ClaimEndedError):
        compare(ended, "mrms", [later])
    with pytest.raises(ClaimEndedError):
        publish_unit(ended, "mrms", "u2", [later], job="j", keep=True)
    assert history(root, "mrms") == [first]

    claim = claim_store(root, "r3")
    same = place(root, "r3", "a.grib2", b"alpha")
    result = compare(claim, "mrms", [same])
    assert result.transitions == ()
    assert result.last == 1
    assert result.entries == (first,)


def test_publish_refuses_bad_names_and_job_before_moving_any_file(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    item = place(root, "run-1", "a.grib2", b"alpha")
    with pytest.raises(ValueError):
        publish_unit(claim, "mr ms", "u1", [item], job="j1", keep=True)
    with pytest.raises(ValueError):
        publish_unit(claim, "mrms", "u/1", [item], job="j1", keep=True)
    with pytest.raises(ValueError):
        publish_unit(claim, "mrms", "u1", [item], job="", keep=True)
    assert (root / item.path).exists()
    assert history(root, "mrms") == []


def test_two_jobs_of_one_claim_with_different_bytes_one_publishes_one_stops(tmp_path, monkeypatch):
    root = tmp_path / "store"
    claim = claim_store(root, "shared")
    barrier = threading.Barrier(2)
    real_append = records.append

    def held_append(*args, **kwargs):
        barrier.wait(timeout=10)
        return real_append(*args, **kwargs)

    monkeypatch.setattr(records, "append", held_append)
    outcomes = {}
    errors = {}

    def job(name: str, unit: str, data: bytes) -> None:
        try:
            item = place(root, "shared", "shared.grib2", data, path=f"runs/shared/incoming/{name}/shared.grib2")
            outcomes[name] = publish_unit(claim, "mrms", unit, [item], job=name, keep=True)
        except BaseException as exc:  # noqa: BLE001
            errors[name] = exc

    threads = [
        threading.Thread(target=job, args=("j1", "u1", b"alpha")),
        threading.Thread(target=job, args=("j2", "u2", b"bravo")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert len(outcomes) == 1, errors
    assert len(errors) == 1, errors
    failure = next(iter(errors.values()))
    assert isinstance(failure, SourceChanged)
    winner = next(iter(outcomes.values()))
    winner_digest = winner.files[0].sha256
    assert current_state(root, "mrms", "shared.grib2") == (1, winner_digest)
    digests = [
        item.sha256
        for entry in history(root, "mrms")
        if isinstance(entry, RetrievalRecord)
        for item in entry.files
        if item.name == "shared.grib2"
    ]
    assert digests == [winner_digest]
    assert read_change_list(root, failure.digest).archive == "mrms"


def test_two_jobs_of_one_claim_with_equal_bytes_both_publish(tmp_path, monkeypatch):
    root = tmp_path / "store"
    claim = claim_store(root, "shared")
    barrier = threading.Barrier(2)
    local = threading.local()
    real_append = records.append

    def held_append(*args, **kwargs):
        if not getattr(local, "seen", False):
            local.seen = True
            barrier.wait(timeout=10)
        return real_append(*args, **kwargs)

    monkeypatch.setattr(records, "append", held_append)
    outcomes = {}
    errors = {}

    def job(name: str, unit: str) -> None:
        try:
            item = place(root, "shared", "shared.grib2", b"alpha", path=f"runs/shared/incoming/{name}/shared.grib2")
            outcomes[name] = publish_unit(claim, "mrms", unit, [item], job=name, keep=True)
        except BaseException as exc:  # noqa: BLE001
            errors[name] = exc

    threads = [
        threading.Thread(target=job, args=("j1", "u1")),
        threading.Thread(target=job, args=("j2", "u2")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    assert set(outcomes) == {"j1", "j2"}
    assert {record.files[0].sha256 for record in outcomes.values()} == {sha(b"alpha")}
    entries = history(root, "mrms")
    assert len(entries) == 2
    assert all(isinstance(entry, RetrievalRecord) for entry in entries)
    for record in outcomes.values():
        assert (root / record.files[0].path).read_bytes() == b"alpha"
        assert record.files[0].change is None


def test_a_unit_held_before_its_record_is_unreadable_and_a_second_publish_wins(tmp_path, monkeypatch):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    reached = threading.Event()
    release = threading.Event()
    local = threading.local()
    real_append = records.append

    def held_append(*args, **kwargs):
        if getattr(local, "held", False) and not reached.is_set():
            reached.set()
            assert release.wait(timeout=10)
        return real_append(*args, **kwargs)

    monkeypatch.setattr(records, "append", held_append)
    errors = {}

    def first_job() -> None:
        local.held = True
        try:
            item = place(root, "run-1", "a.grib2", b"alpha", path="runs/run-1/incoming/held/a.grib2")
            publish_unit(claim, "mrms", "u1", [item], job="j1", keep=True)
        except BaseException as exc:  # noqa: BLE001
            errors["held"] = exc

    thread = threading.Thread(target=first_job)
    thread.start()
    assert reached.wait(timeout=10)
    assert newest_record(root, "mrms", "u1") is None
    second = place(root, "run-1", "a.grib2", b"alpha", path="runs/run-1/incoming/second/a.grib2")
    published = publish_unit(claim, "mrms", "u1", [second], job="j2", keep=True)
    assert published.claim == claim.number
    assert published.previous is None
    release.set()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert isinstance(errors.get("held"), UnitPublished)
    assert history(root, "mrms") == [published]


KILL_SCRIPT = """
import json
import os
import sys

from hydro_fetch.acquisition.claim import join_claim
from hydro_fetch.acquisition.records import RetrievedFile, publish_unit

root, run, archive, unit, job, spec_text, stop_text = sys.argv[1:8]
stop = int(stop_text)
claim = join_claim(root, run)
if claim is None:
    raise SystemExit(4)
counter = [0]


def wrap(name):
    original = getattr(os, name)

    def inner(*args, **kwargs):
        counter[0] += 1
        if counter[0] == stop:
            os._exit(9)
        return original(*args, **kwargs)

    setattr(os, name, inner)


for name in ("replace", "link", "unlink"):
    wrap(name)

files = [RetrievedFile(**item) for item in json.loads(spec_text)]
publish_unit(claim, archive, unit, files, job=job, keep=True)
"""


def run_kill_child(root: Path, files: list[RetrievedFile], stop: int) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_SRC) + os.pathsep + env.get("PYTHONPATH", "")
    spec = json.dumps([asdict(item) for item in files])
    return subprocess.run(
        [sys.executable, "-c", KILL_SCRIPT, str(root), "run-1", "mrms", "u1", "j1", spec, str(stop)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def finish_unit(root: Path) -> RetrievalRecord:
    state_ended(root, 1, "test")
    claim = claim_store(root, "run-1")
    remove_run_files(claim)
    first = place(root, "run-1", "a.grib2", b"alpha")
    second = place(root, "run-1", "b.grib2", b"bravo")
    return publish_unit(claim, "mrms", "u1", [first, second], job="j2", keep=True)


def test_a_child_stopped_at_each_file_operation_leaves_no_partial_record_and_the_next_claim_completes(
    tmp_path,
):
    counts = {}
    for stop in (1, 2, 3, 4):
        root = tmp_path / f"case-{stop}" / "store"
        first = place(root, "run-1", "a.grib2", b"alpha")
        second = place(root, "run-1", "b.grib2", b"bravo")
        claim_store(root, "run-1")
        result = run_kill_child(root, [first, second], stop)
        assert result.returncode == 9, result.stderr
        counts[stop] = len(history(root, "mrms"))
        if stop <= 3:
            assert history(root, "mrms") == []
            assert newest_record(root, "mrms", "u1") is None
            record = finish_unit(root)
            assert newest_record(root, "mrms", "u1") == record
            assert history(root, "mrms") == [record]
            for item in record.files:
                assert (root / item.path).read_bytes() in (b"alpha", b"bravo")
        else:
            # killed between linking the record and removing its temporary name: the record is complete
            record = newest_record(root, "mrms", "u1")
            assert record is not None
            assert len(history(root, "mrms")) == 1
            for item in record.files:
                assert (root / item.path).read_bytes() in (b"alpha", b"bravo")
    assert counts == {1: 0, 2: 0, 3: 0, 4: 1}

    root = tmp_path / "case-done" / "store"
    first = place(root, "run-1", "a.grib2", b"alpha")
    second = place(root, "run-1", "b.grib2", b"bravo")
    claim_store(root, "run-1")
    result = run_kill_child(root, [first, second], 5)
    assert result.returncode == 0, result.stderr
    record = newest_record(root, "mrms", "u1")
    assert record is not None
    assert len(history(root, "mrms")) == 1
    for item in record.files:
        assert (root / item.path).read_bytes() in (b"alpha", b"bravo")


def test_source_changed_is_a_retrieval_error_that_halts_the_run():
    error = SourceChanged("d" * 64, "changes/list.json")
    assert isinstance(error, RetrievalError)
    assert error.exit_status == 2
    assert error.halts is True


def test_clear_unit_removes_whole_unfinished_and_moved_files_without_a_record(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    folder = clear_unit(claim, "mrms", "u1", ["a.grib2", "b.grib2"])
    (folder / "a.grib2").write_bytes(b"whole")
    (folder / "0123456789abcdef.part").write_bytes(b"half")
    (folder / "sub").mkdir()
    (folder / "sub" / "b.grib2").write_bytes(b"nested")
    placed = root / "runs" / "run-1" / "files"
    placed.mkdir(parents=True)
    moved = placed / f"{sha(b'whole')}-a.grib2"
    moved.write_bytes(b"whole")
    other = placed / f"{sha(b'else')}-other.grib2"
    other.write_bytes(b"else")
    again = clear_unit(claim, "mrms", "u1", ["a.grib2", "b.grib2"])
    assert again == folder
    assert folder.is_dir()
    assert list(folder.iterdir()) == []
    assert not moved.exists()
    assert other.read_bytes() == b"else"


def test_clear_unit_keeps_a_file_a_record_names(tmp_path):
    root = tmp_path / "store"
    claim = claim_store(root, "run-1")
    item = place(root, "run-1", "a.grib2", b"alpha", path="runs/run-1/incoming/mrms/u1/a.grib2")
    published = publish_unit(claim, "mrms", "u1", [item], job="j1", keep=False)
    recorded = root / published.files[0].path
    assert recorded.parent == root / "runs" / "run-1" / "files"
    stray = recorded.parent / f"{sha(b'beta')}-a.grib2"
    stray.write_bytes(b"beta")
    clear_unit(claim, "mrms", "u1", ["a.grib2"])
    assert recorded.read_bytes() == b"alpha"
    assert not stray.exists()

    folder = clear_unit(claim, "mrms", "u2", ["kept.grib2"])
    inside = folder / "kept.grib2"
    inside.write_bytes(b"kept")
    kept = RetrievalRecord(
        archive="mrms",
        unit="u2",
        claim=claim.number,
        run="run-1",
        job="j1",
        kept=True,
        previous=None,
        files=(
            RetrievedFile(
                name="kept.grib2",
                address="https://example.invalid/kept.grib2",
                retrieved_at="2026-12-29T20:00:00Z",
                length=4,
                sha256=sha(b"kept"),
                mark=None,
                days=(),
                area="conus",
                path="runs/run-1/incoming/mrms/u2/kept.grib2",
            ),
        ),
    )
    records.append(root, "mrms", kept, 2)
    clear_unit(claim, "mrms", "u2", ["kept.grib2"])
    assert [path.name for path in folder.iterdir()] == ["kept.grib2"]
    assert inside.read_bytes() == b"kept"
