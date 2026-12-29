"""Tests of the rulings file: reading it from empty, scoping an entry and refusing unknown targets."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from hydro_fetch.equivalence import rulings

ROOT = Path(__file__).resolve().parents[2]
ITEM = "_old_code_to_refactor/a.py:1-4"
OTHER = "_old_code_to_refactor/b.py:10-20"


def _write(root: Path, text: str) -> Path:
    path = root / "tests" / "equivalence" / "rulings.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _entry(**changes: str) -> str:
    fields = {
        "kind": '"defect"',
        "item": f'"{ITEM}"',
        "output": '"total"',
        "cases": '["gaps", "plain"]',
        "decision": '"corrected"',
        "date": "2026-12-01",
        "words": '"the total fills gaps with the mean"',
    }
    fields.update(changes)
    body = "\n".join(f"{name} = {value}" for name, value in fields.items())
    return "[[ruling]]\n" + body + "\n"


def test_the_committed_file_exists():
    got = rulings.read(ROOT)

    assert got.path == ROOT / "tests" / "equivalence" / "rulings.toml"


def test_entries_are_read_with_every_field(tmp_path: Path):
    text = (
        _entry(kind='"defect"', decision='"kept"', output='"mean"', cases='["plain"]', date="2026-11-30")
        + "\n"
        + _entry()
        + "\n"
        + _entry(kind='"tolerance"', decision='"allowed by the measured drift"', output='"total"', cases='["gaps"]')
        + "\n"
        + _entry(kind='"renewal"', decision='"renew"', cases='["gaps", "plain"]', output='"mean"')
        + "\n"
        + _entry(kind='"unverified"', decision='"accepted"', item=f'"{OTHER}"', output='"count"', cases='["one"]')
    )
    _write(tmp_path, text)

    got = rulings.read(tmp_path)

    assert [entry.kind for entry in got.entries] == ["defect", "defect", "tolerance", "renewal", "unverified"]
    first = got.entries[0]
    assert first == rulings.Ruling(
        kind="defect",
        item=ITEM,
        output="mean",
        cases=("plain",),
        decision="kept",
        date=datetime.date(2026, 11, 30),
        words="the total fills gaps with the mean",
    )
    assert got.entries[4].item == OTHER
    assert got.entries[1].date == datetime.date(2026, 12, 1)


def test_an_entry_governs_only_its_item_output_and_named_cases(tmp_path: Path):
    text = _entry(kind='"unverified"', decision='"accepted"', output='"total"', cases='["gaps"]')
    _write(tmp_path, text)

    got = rulings.read(tmp_path)

    assert len(got.for_output(ITEM, "total", "gaps")) == 1
    assert got.for_output(ITEM, "total", "plain") == ()
    assert got.for_output(ITEM, "mean", "gaps") == ()
    assert got.for_output(OTHER, "total", "gaps") == ()
    assert len(got.for_item(ITEM)) == 1
    assert got.for_item(OTHER) == ()


def test_existing_targets_are_required(tmp_path: Path):
    _write(tmp_path, _entry())
    good = [rulings.Target(ITEM, outputs=("total", "mean"), cases=("gaps", "plain"))]

    assert len(rulings.read(tmp_path, targets=good).entries) == 1

    with pytest.raises(rulings.RulingError, match="no item"):
        rulings.read(tmp_path, targets=[rulings.Target(OTHER, outputs=("total",), cases=("gaps", "plain"))])
    with pytest.raises(rulings.RulingError, match="no output"):
        rulings.read(tmp_path, targets=[rulings.Target(ITEM, outputs=("mean",), cases=("gaps", "plain"))])
    with pytest.raises(rulings.RulingError, match="no case 'plain'"):
        rulings.read(tmp_path, targets=[rulings.Target(ITEM, outputs=("total",), cases=("gaps",))])
    with pytest.raises(rulings.RulingError, match="no case"):
        rulings.read(tmp_path, targets=[rulings.Target(ITEM, outputs=("total",), cases=())])


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (_entry(kind='"opinion"'), "kind must be one of"),
        (_entry(decision='"maybe"'), "a defect decision must be one of"),
        (_entry(cases="[]"), "cases must be a non-empty list"),
        (_entry(cases='["gaps", "gaps"]'), "names a case twice"),
        (_entry(item='"not-an-item"'), "is not an item key"),
        (_entry(date='"2026-12-01"'), "date must be a TOML date"),
        (_entry(words='""'), "words must be non-empty"),
        (_entry(output='""'), "output must be a non-empty name"),
        (_entry() + "extra = 1\n", "unknown fields"),
        ("[[other]]\nvalue = 1\n", "unknown tables"),
        ('[ruling]\nkind = "defect"\n', "must be an array of tables"),
        ("[ruling\n", "rulings.toml"),
        (_entry() + "\n" + _entry(), "repeats a defect ruling"),
    ],
)
def test_a_malformed_file_or_entry_is_refused(tmp_path: Path, text: str, message: str):
    _write(tmp_path, text)

    with pytest.raises(rulings.RulingError, match=message):
        rulings.read(tmp_path)


def test_an_entry_with_a_missing_field_is_refused(tmp_path: Path):
    _write(tmp_path, _entry().replace('words = "the total fills gaps with the mean"\n', ""))

    with pytest.raises(rulings.RulingError, match="lacks fields: words"):
        rulings.read(tmp_path)


def test_a_missing_rulings_file_is_refused(tmp_path: Path):
    with pytest.raises(rulings.RulingError, match="cannot be read"):
        rulings.read(tmp_path)
