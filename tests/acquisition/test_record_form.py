"""The retrieval record: its form, reading back equal, the numbered history and missing files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.records import (
    Change,
    NumberTaken,
    RecordFormError,
    RetrievalRecord,
    RetrievedFile,
    Withdrawal,
    append,
    file_path,
    history,
    missing_files,
    newest_record,
    read_record,
)

DIGEST = "a" * 64
SECOND = "b" * 64
LIST = "c" * 64


def make_file(name: str = "a.grib2", digest: str = DIGEST, **overrides) -> RetrievedFile:
    values = {
        "name": name,
        "address": f"https://example.invalid/files/{name}",
        "retrieved_at": "2026-12-29T20:00:00Z",
        "length": 10,
        "sha256": digest[0] * 64 if len(digest) == 1 else digest,
        "mark": '"etag-1"',
        "days": ("2026-12-29",),
        "area": "conus",
        "path": f"files/{digest[:2]}/{digest}-{name}",
        "change": None,
    }
    values.update(overrides)
    return RetrievedFile(**values)


def make_record(**overrides) -> RetrievalRecord:
    values = {
        "archive": "mrms",
        "unit": "20261229",
        "claim": 1,
        "run": "run-20261229",
        "job": "j1",
        "kept": True,
        "previous": None,
        "files": (make_file(),),
    }
    values.update(overrides)
    return RetrievalRecord(**values)


def make_withdrawal(**overrides) -> Withdrawal:
    values = {
        "archive": "mrms",
        "claim": 2,
        "run": "run-20261229",
        "name": "a.grib2",
        "previous": 1,
        "state": DIGEST,
        "list": LIST,
    }
    values.update(overrides)
    return Withdrawal(**values)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_record_reads_back_equal_and_is_complete_while_its_claim_is_open(tmp_path):
    root = tmp_path / "store"
    with claimed(root, "run-1") as claim:
        first = make_record(claim=claim.number)
        append(root, "mrms", first, 1)
        assert read_record(root, "mrms", 1) == first
        second = make_record(
            claim=claim.number,
            unit="20261229",
            previous=1,
            files=(
                make_file(),
                make_file(
                    name="b.grib2",
                    digest=SECOND,
                    mark=None,
                    days=("2026-12-29", "2026-12-30"),
                    area="conus west",
                    path=f"files/{SECOND[:2]}/{SECOND}-b.grib2",
                    change=Change(number=1, list=LIST),
                ),
            ),
        )
        append(root, "mrms", second, 2)
        assert read_record(root, "mrms", 2) == second
        # complete while the claim is still open
        assert newest_record(root, "mrms", "20261229") == second


def test_record_text_is_canonical_json(tmp_path):
    root = tmp_path / "store"
    record = make_record()
    path = append(root, "mrms", record, 1)
    raw = path.read_bytes()
    assert raw.endswith(b"}")
    assert raw == json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def test_record_fields_follow_the_table(tmp_path):
    root = tmp_path / "store"
    append(root, "mrms", make_record(), 1)
    data = json.loads((root / "records" / "mrms" / "1.json").read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert data["kind"] == "retrieval"
    assert set(data) == {
        "schema",
        "kind",
        "archive",
        "unit",
        "claim",
        "run",
        "job",
        "kept",
        "previous",
        "files",
    }
    entry = data["files"][0]
    assert set(entry) == {
        "name",
        "address",
        "retrieved_at",
        "length",
        "sha256",
        "mark",
        "days",
        "area",
        "path",
        "change",
    }
    assert entry["change"] is None
    assert entry["days"] == ["2026-12-29"]

    withdrawal = make_withdrawal()
    append(root, "mrms", withdrawal, 2)
    assert read_record(root, "mrms", 2) == withdrawal
    data = json.loads((root / "records" / "mrms" / "2.json").read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert data["kind"] == "withdrawal"
    assert set(data) == {"schema", "kind", "archive", "claim", "run", "name", "previous", "state", "list"}


def test_second_entry_for_one_number_is_refused_and_changes_nothing(tmp_path):
    root = tmp_path / "store"
    first = make_record()
    path = append(root, "mrms", first, 1)
    before = path.read_bytes()
    other = make_record(unit="other-unit", files=(make_file(name="other.grib2"),))
    with pytest.raises(NumberTaken):
        append(root, "mrms", other, 1)
    assert read_record(root, "mrms", 1) == first
    assert path.read_bytes() == before
    assert sorted(item.name for item in path.parent.iterdir()) == ["1.json"]


def test_history_reads_entries_in_order_and_stops_at_the_first_gap(tmp_path):
    root = tmp_path / "store"
    first = make_record(unit="u1")
    second = make_record(unit="u2", previous=None, files=(make_file(name="b.grib2", digest=SECOND),))
    withdrawal = make_withdrawal()
    append(root, "mrms", first, 1)
    append(root, "mrms", second, 2)
    append(root, "mrms", withdrawal, 3)
    assert history(root, "mrms") == [first, second, withdrawal]
    assert history(root, "mrms", after=1) == [second, withdrawal]
    assert history(root, "mrms", after=3) == []
    # an entry past a missing number cannot be seen
    fourth = make_record(unit="u4")
    append(root, "mrms", fourth, 5)
    assert history(root, "mrms") == [first, second, withdrawal]
    assert history(root, "mrms", after=4) == [fourth]


def test_newest_record_is_none_without_a_record_and_ignores_other_units_and_withdrawals(tmp_path):
    root = tmp_path / "store"
    assert newest_record(root, "mrms", "20261229") is None
    first = make_record(unit="20261229")
    append(root, "mrms", first, 1)
    append(root, "mrms", make_withdrawal(previous=1), 2)
    other_unit = make_record(unit="20261230", files=(make_file(name="b.grib2", digest=SECOND),))
    append(root, "mrms", other_unit, 3)
    assert newest_record(root, "mrms", "20261229") == first
    assert newest_record(root, "mrms", "20261230") == other_unit
    assert newest_record(root, "mrms", "missing") is None
    newer = make_record(unit="20261229", previous=1)
    append(root, "mrms", newer, 4)
    assert newest_record(root, "mrms", "20261229") == newer


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.pop("unit"),
        lambda data: data.__setitem__("extra", 1),
        lambda data: data.__setitem__("schema", 2),
        lambda data: data.__setitem__("kind", "other"),
        lambda data: data.__setitem__("claim", 0),
        lambda data: data.__setitem__("kept", "yes"),
        lambda data: data.__setitem__("previous", 0),
        lambda data: data.__setitem__("job", ""),
        lambda data: data.__setitem__("files", {}),
        lambda data: data["files"][0].pop("mark"),
        lambda data: data["files"][0].__setitem__("unknown", 1),
        lambda data: data["files"][0].__setitem__("length", -1),
        lambda data: data["files"][0].__setitem__("length", "10"),
        lambda data: data["files"][0].__setitem__("mark", 7),
        lambda data: data["files"][0].__setitem__("days", "2026-12-29"),
        lambda data: data["files"][0].__setitem__("days", [1]),
        lambda data: data["files"][0].__setitem__("path", "/etc/passwd"),
        lambda data: data["files"][0].__setitem__("path", "../outside"),
        lambda data: data["files"][0].__setitem__("path", "a/../../b"),
        lambda data: data["files"][0].__setitem__("change", {"number": 1}),
        lambda data: data["files"][0].__setitem__("change", {"number": 1, "list": LIST, "x": 1}),
        lambda data: data["files"][0].__setitem__("change", "abc"),
    ],
)
def test_read_record_refuses_a_record_with_unknown_or_missing_fields(tmp_path, mutate):
    root = tmp_path / "store"
    append(root, "mrms", make_record(), 1)
    path = root / "records" / "mrms" / "1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    write_json(path, data)
    with pytest.raises(RecordFormError):
        read_record(root, "mrms", 1)


def test_read_record_refuses_broken_json_and_non_objects(tmp_path):
    root = tmp_path / "store"
    path = root / "records" / "mrms" / "1.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(RecordFormError):
        read_record(root, "mrms", 1)
    write_json(path, [1, 2, 3])
    with pytest.raises(RecordFormError):
        read_record(root, "mrms", 1)


def test_read_record_refuses_a_record_that_names_another_archive(tmp_path):
    root = tmp_path / "store"
    append(root, "mrms", make_record(), 1)
    other = root / "records" / "aorc"
    other.mkdir(parents=True)
    (other / "1.json").write_bytes((root / "records" / "mrms" / "1.json").read_bytes())
    with pytest.raises(RecordFormError):
        read_record(root, "aorc", 1)


def test_names_of_archive_unit_and_run_must_be_short_names(tmp_path):
    root = tmp_path / "store"
    record = make_record()
    for bad in ("../escape", "a/b", "with space", ".", "..", ""):
        with pytest.raises(ValueError):
            append(root, bad, record, 1)
        with pytest.raises(ValueError):
            make_record(unit=bad)
        with pytest.raises(ValueError):
            make_record(run=bad)
    with pytest.raises(ValueError):
        append(root, "aorc", record, 1)
    good = make_record(archive="Mrms_2min-2026.12", unit="u_1-a.2", run="r_1-a.2")
    append(root, "Mrms_2min-2026.12", good, 1)
    assert read_record(root, "Mrms_2min-2026.12", 1) == good


def test_append_refuses_wrong_types_numbers_and_archives(tmp_path):
    root = tmp_path / "store"
    record = make_record()
    bad_entry: Any = "not a record"
    with pytest.raises(TypeError):
        append(root, "mrms", bad_entry, 1)
    with pytest.raises(ValueError):
        append(root, "aorc", record, 1)
    with pytest.raises(ValueError):
        append(root, "mrms", record, 0)
    bad_number: Any = 1.5
    with pytest.raises(ValueError):
        append(root, "mrms", record, bad_number)
    with pytest.raises(ValueError):
        read_record(root, "mrms", 0)
    with pytest.raises(ValueError):
        history(root, "mrms", after=-1)


def test_missing_files_names_gone_or_wrong_length_files_in_record_order(tmp_path):
    root = tmp_path / "store"
    good = make_file(name="good.grib2", length=5, path="files/aa/good.grib2")
    gone = make_file(name="gone.grib2", length=5, path="files/bb/gone.grib2")
    short = make_file(name="short.grib2", length=5, path="files/cc/short.grib2")
    for item, content in ((good, b"12345"), (short, b"123")):
        path = file_path(root, item)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    record = make_record(files=(gone, good, short))
    assert missing_files(root, record) == ["gone.grib2", "short.grib2"]
    assert missing_files(root, make_record(files=(good,))) == []


def test_missing_files_accepts_a_file_path_as_a_text(tmp_path):
    root = tmp_path / "store"
    assert file_path(root, "files/aa/x.grib2") == root / "files" / "aa" / "x.grib2"
    item = make_file(name="x.grib2", path="files/aa/x.grib2")
    assert file_path(root, item) == root / "files" / "aa" / "x.grib2"
    with pytest.raises(RecordFormError):
        file_path(root, "/etc/passwd")
    with pytest.raises(RecordFormError):
        file_path(root, "../outside")


def test_file_path_refuses_escaping_text_in_a_record():
    for bad in ("/absolute/path", "../up", "a/../../b"):
        with pytest.raises(RecordFormError):
            make_file(path=bad)
    with pytest.raises(RecordFormError):
        make_file(days="not-a-list")
    with pytest.raises(RecordFormError):
        make_file(change={"number": 1, "list": LIST})
