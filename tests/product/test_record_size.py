"""The two forms of the list of source files, the merged inputs and the size of a long series."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path

import pytest

from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.record import (
    ROOT_ID,
    SIDECAR_SUFFIX,
    ParentRecord,
    Record,
    Retrieval,
    build_record,
    lasting_digest,
)

AREA = "POLYGON ((-130 20, -60 20, -60 55, -130 55, -130 20))"
MARK = '"d41d8cd98f00b204e9800998ecf8427e"'
FIRST = date(2001, 1, 1)
ADDRESS = "https://noaa-mrms-pds.s3.amazonaws.com/CONUS/PrecipRate_00.00/"
LIMIT = 5_000_000


def name_of(day: date, index: int = 0) -> str:
    return f"MRMS_PrecipRate_00.00_{day:%Y%m%d}-{index // 30:02}{index % 30 * 2:02}00.grib2.gz"


def retrieval(day: date, index: int = 0, mark: str | None = MARK, days: tuple[str, ...] | None = None) -> Retrieval:
    name = name_of(day, index)
    days = days or (day.isoformat(), day.isoformat())
    return Retrieval(ADDRESS + name, "2026-02-02T00:00:00Z", 1_000_000, "a" * 64, "mrms", name, days, AREA, mark)


def fields(first: date, last: date, configuration: str = "c" * 64) -> dict[str, str]:
    span = {"valid_time": [f"{first}T00:00:00Z", f"{last}T23:58:00Z"], "horizontal": {"crs": "EPSG:4326"}}
    values = {
        "source_list": [{"key": "k" * 64, "dataset": "mrms"}],
        "step_list": [],
        "requested_span": span,
        "retrieved_span": span,
        "code_identity": "b" * 40,
        "config_identity": configuration,
        "value_versions": {"options": [], "shared": {"labels": ["1"]}},
        "lost_days": [],
        "product_class": "grid",
    }
    return {name: canonical_json(value) for name, value in values.items()}


def parent(path: str, record: Record) -> ParentRecord:
    return ParentRecord(Path(path), hashlib.sha256(path.encode()).hexdigest(), json.loads(record.sidecar()))


def daily(day: date, files: int = 1, **facts) -> ParentRecord:
    record = build_record(
        f"mrms_{day:%Y%m%d}.nc",
        fields=fields(day, day),
        inputs=[retrieval(day, index, **facts) for index in range(files)],
        volatile={"host": "node1"},
    )
    return parent(f"mrms_{day:%Y%m%d}.nc", record)


def series(parents: list[ParentRecord], name: str = "series.nc") -> Record:
    return build_record(name, fields=fields(FIRST, FIRST + timedelta(days=len(parents) - 1)), inputs=parents)


def graph(record: Record) -> dict:
    return {entity["@id"]: entity for entity in record.document["@graph"]}


def sources(record: Record) -> list:
    return json.loads(graph(record)[ROOT_ID]["source_files"])


def checksum(*pairs) -> str:
    text = json.dumps(sorted(pairs, key=lambda pair: pair[0]), separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def test_a_retrieved_product_names_each_file_and_each_retrieval():
    record = series([daily(FIRST)])
    own = build_record("a.nc", fields=fields(FIRST, FIRST), inputs=[retrieval(FIRST), retrieval(FIRST, 1, mark=None)])
    (group,) = sources(own)
    assert group["files"] == [{"name": name_of(FIRST), "mark": MARK}, {"name": name_of(FIRST, 1), "mark": None}]
    entries = [entity for entity in graph(own).values() if "url" in entity]
    assert {entry["url"] for entry in entries} == {ADDRESS + name_of(FIRST), ADDRESS + name_of(FIRST, 1)}
    assert all(entry["sha256"] == "a" * 64 and entry["retrievedAt"] for entry in entries)
    assert ADDRESS not in record.sidecar()


def test_a_derived_product_states_one_checksum_for_each_day_and_no_fact_of_a_file():
    record = series([daily(FIRST + timedelta(days=n), files=2) for n in range(3)])
    (group,) = sources(record)
    assert (group["dataset"], group["area"]) == ("mrms", AREA)
    assert [days for days, _ in group["checksums"]] == [
        [day, day] for day in ("2001-01-01", "2001-01-02", "2001-01-03")
    ]
    for text in (record.in_band(), record.sidecar()):
        assert "grib2" not in text and ADDRESS not in text and "d41d8cd98f" not in text


def test_the_checksum_is_that_of_the_sorted_names_and_marks():
    record = series(
        [
            parent(
                "a.nc",
                build_record(
                    "a.nc", fields=fields(FIRST, FIRST), inputs=[retrieval(FIRST, 1, mark=None), retrieval(FIRST)]
                ),
            )
        ]
    )
    assert sources(record)[0]["checksums"][0][1] == checksum([name_of(FIRST), MARK], [name_of(FIRST, 1), None])


def entries_of(record: Record) -> dict:
    return {key: entity for key, entity in graph(record).items() if key.startswith("#input-")}


def named(record: Record) -> set[tuple[str, str, str]]:
    """The name, payload digest and record digest of every file of every input entry."""
    found = set()
    for entity in entries_of(record).values():
        table = json.loads(entity.get("inputFiles", "{}"))
        count = len(table.get("name", [None]))
        for index in range(count):
            found.add(
                tuple(table[key][index] if key in table else entity[key] for key in ("name", "sha256", "recordSha256"))
            )
    return found


def identity_of(item: ParentRecord, folder: Path) -> tuple[str, str, str]:
    sidecar = folder / (item.path.name + SIDECAR_SUFFIX)
    sidecar.write_text(json.dumps(item.document), encoding="utf-8")
    return item.path.name, item.digest, lasting_digest(sidecar)


def test_each_parent_is_found_by_name_payload_digest_and_record_digest(tmp_path):
    parents = [daily(FIRST + timedelta(days=n)) for n in range(3)]
    record = series(parents)
    (entry,) = entries_of(record).values()
    assert entry["name"] == "3" and entry["softwareVersion"]
    assert named(record) == {identity_of(item, tmp_path) for item in parents}


def test_after_three_stages_every_earlier_file_is_named_and_the_chain_ends_at_retrieved_products(tmp_path):
    first = [daily(FIRST + timedelta(days=n)) for n in range(4)]
    second = [parent(f"two{n}.nc", series(first[n : n + 2], f"two{n}.nc")) for n in (0, 2)]
    third = [parent("three.nc", series(second, "three.nc"))]
    record = series(third, "four.nc")
    assert named(record) == {identity_of(item, tmp_path) for item in (*first, *second, *third)}
    entries, ids = graph(record), [ref["@id"] for ref in graph(record)["#action"]["object"]]
    while "isBasedOn" in entries[ids[0]]:
        ids = [ref["@id"] for key in ids for ref in entries[key]["isBasedOn"]]
    ends = [entries[key] for key in ids]
    assert {name for entry in ends for name in json.loads(entry["inputFiles"])["name"]} == {
        item.path.name for item in first
    }


def test_neither_the_order_of_the_parents_nor_a_missing_sidecar_changes_a_byte():
    parents = [daily(FIRST + timedelta(days=n)) for n in range(3)]
    # Without the sidecar a parent is read from the record inside it, which has no fact of its run.
    inside = build_record(parents[0].path.name, fields=fields(FIRST, FIRST), inputs=[retrieval(FIRST)])
    without = ParentRecord(parents[0].path, parents[0].digest, json.loads(inside.in_band()))
    assert series(parents).in_band() == series([parents[2], parents[1], without]).in_band()


def test_two_marks_for_a_day_leave_two_checksums_also_through_a_step_between():
    one, other = daily(FIRST), daily(FIRST, mark="new")
    direct = build_record("c.nc", fields=fields(FIRST, FIRST), inputs=[one, other])
    assert len(sources(direct)[0]["checksums"]) == 2
    steps = [
        parent(f"s{n}.nc", build_record(f"s{n}.nc", fields=fields(FIRST, FIRST), inputs=[item]))
        for n, item in enumerate((one, other))
    ]
    through = build_record("c.nc", fields=fields(FIRST, FIRST), inputs=steps)
    assert sources(through) == sources(direct)


def test_a_parent_without_a_record_keeps_its_path_and_the_history_stays_incomplete():
    orphan = ParentRecord(Path("/data/orphan.nc"), "2" * 64)
    child = series([daily(FIRST), orphan])
    later = series([parent("child.nc", child)], "later.nc")
    for record in (child, later):
        assert record.fields["chain_complete"] == "false"
        assert [entry["identifier"] for entry in entries_of(record).values() if "identifier" in entry] == [
            "/data/orphan.nc"
        ]


def bytes_for(parents: list[ParentRecord]) -> int:
    return len(series(parents).sidecar().encode())


def test_the_size_grows_by_the_day_and_not_by_the_files_of_a_day():
    assert abs(bytes_for([daily(FIRST, files=720)]) - bytes_for([daily(FIRST)])) == 0
    days = [daily(FIRST + timedelta(days=n)) for n in range(120)]
    half, whole = bytes_for(days[:60]), bytes_for(days)
    assert whole + (whole - half) / 60 * (7541 - 120) < LIMIT


@pytest.mark.skipif(not os.environ.get("HYDRO_FETCH_FULL"), reason="set HYDRO_FETCH_FULL=1")
def test_the_record_of_7541_days_of_720_files_is_below_the_limit(capsys):
    # One day is built whole; the others differ from it in their day alone.
    template = daily(FIRST, files=720).reduced()
    text = json.dumps(template.document)
    checksums = json.loads(template.root["source_files"])[0]["checksums"][0][1]

    def day_parent(number: int) -> ParentRecord:
        day = FIRST + timedelta(days=number)
        made = text.replace("2001-01-01", day.isoformat()).replace("20010101", f"{day:%Y%m%d}")
        made = made.replace(checksums, hashlib.sha256(day.isoformat().encode()).hexdigest())
        return ParentRecord(
            Path(f"mrms_{day:%Y%m%d}.nc"),
            hashlib.sha256(day.isoformat().encode()).hexdigest(),
            json.loads(made),
            hashlib.sha256(made.encode()).hexdigest(),
        )

    parents = [day_parent(number) for number in range(7541)]
    direct = series(parents)
    sizes = len(direct.in_band().encode()), len(direct.sidecar().encode())
    # One step between: each day is made into another daily product first.
    steps = [
        parent(f"step_{number:04}.nc", build_record(f"step_{number:04}.nc", fields=fields(day, day), inputs=[item]))
        for number, item in enumerate(parents)
        for day in [FIRST + timedelta(days=number)]
    ]
    between = series(steps)
    with capsys.disabled():
        print(
            f"\n7541 days: in the file {sizes[0]} B, beside it {sizes[1]} B; "
            f"with a step between {len(between.sidecar().encode())} B"
        )
    assert max(sizes) < LIMIT
