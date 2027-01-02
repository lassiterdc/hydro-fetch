"""Merged input entries read back from a parent's record lose and invent nothing."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from hydro_fetch.product.record import ACTION_ID, ParentRecord, build_record, input_id

from .test_record_size import FIRST, daily, fields, graph, identity_of, named, parent, retrieval, series


def _day(number: int, configuration: str, mark: str = "v1") -> ParentRecord:
    day = FIRST + timedelta(days=number)
    record = build_record(
        f"mrms_{number}.nc", fields=fields(day, day, configuration), inputs=[retrieval(day, mark=mark)]
    )
    return parent(f"mrms_{number}.nc", record)


def _config_by_name(record) -> dict[str, str]:
    """The configuration stated for each daily file, whether in the entry or in its table."""
    found = {}
    for key, entity in graph(record).items():
        if not key.startswith("#input-"):
            continue
        table = json.loads(entity.get("inputFiles", "{}"))
        names = table.get("name", [entity["name"]])
        for index, name in enumerate(names):
            if name.startswith("mrms_"):
                found[name] = (
                    table["config_identity"][index] if "config_identity" in table else entity["config_identity"]
                )
    return found


def test_an_entry_with_differing_facts_keeps_each_file_s_facts_through_a_further_stage(tmp_path: Path):
    days = [_day(0, "one"), _day(1, "two"), _day(2, "one")]
    # Two middle products share a day, so its entry is read back from two records.
    middle = [parent("left.nc", series(days[:2], "left.nc")), parent("right.nc", series(days[1:], "right.nc"))]
    record = series(middle, "end.nc")
    assert _config_by_name(record) == {f"mrms_{n}.nc": json.dumps(text) for n, text in enumerate(("one", "two", "one"))}
    assert named(record) == {identity_of(item, tmp_path) for item in (*days, *middle)}


def test_the_id_of_a_derived_input_is_that_of_the_entry_written_for_it():
    derived = parent("sum.nc", series([daily(FIRST + timedelta(days=n)) for n in range(3)], "sum.nc"))
    child = series([derived], "child.nc")
    assert graph(child)[ACTION_ID]["object"] == [{"@id": input_id(derived)}]
    assert input_id(derived) == input_id(derived.reduced())
