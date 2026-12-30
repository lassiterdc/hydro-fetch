"""Tests of the divergence ledger: its frozen rows, its version and lagging options."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

import pytest

from hydro_fetch.equivalence import divergence_ledger as dl
from hydro_fetch.product.options import load_registry

from . import ledger_package
from .ledger_package import git

ROW = {
    "pair_id": "pair-x",
    "pre_refactor_location": "old.module:legacy",
    "current_side_location": "new.module:current",
    "current_side_ast_digest": "sha256:aaaa",
    "pre_refactor_ast_digest": "sha256:bbbb",
    "departure": "the current method changed a constant",
    "reason": "the old constant was wrong",
    "assumption_set": "inputs are finite",
    "measured_consequence": "unmeasured",
    "date": "2026-12-29",
    "snapshot_path": "_old_code_to_refactor/x.py",
    "superseded_by": "pair-y",
    "retired_in": "2027-01-01",
    "final_digest": "sha256:bbbb",
    "licence": "Tolerance",
}


def _render(values: Mapping[str, object], restamps: str = "") -> str:
    lines = ["[[row]]"]
    lines.extend(f"{name} = {json.dumps(value)}" for name, value in values.items())
    if restamps:
        lines.append("")
        lines.append(restamps)
    return "\n".join(lines) + "\n"


def test_the_real_ledger_starts_with_a_comment_and_loads():
    text = dl.LEDGER_PATH.read_text(encoding="utf-8")
    assert text.splitlines()[0].startswith("#")
    ledger = dl.load()
    assert ledger.version == dl.version_of(dl.LEDGER_PATH.read_bytes())
    assert ledger.unmeasured == sum(1 for row in ledger.rows if row.measured_consequence == "unmeasured")


def test_a_row_with_every_field_loads():
    restamp = (
        '[[row.restamps]]\ndigest = "sha256:cccc"\nreason = "the change altered no departure"\ndate = "2026-12-30"\n'
    )
    ledger = dl.parse(_render(ROW, restamp))
    assert len(ledger.rows) == 1
    row = ledger.rows[0]
    assert row.pair_id == "pair-x"
    assert row.snapshot_path == "_old_code_to_refactor/x.py"
    assert row.superseded_by == "pair-y"
    assert row.retired_in == "2027-01-01"
    assert row.final_digest == "sha256:bbbb"
    assert row.licence == "Tolerance"
    assert row.measured_consequence == "unmeasured"
    assert len(row.restamps) == 1
    assert row.restamps[0].digest == "sha256:cccc"
    assert ledger.unmeasured == 1


@pytest.mark.parametrize("field", ["reason", "assumption_set", "measured_consequence"])
@pytest.mark.parametrize("empty", [False, True], ids=["missing", "empty"])
def test_a_required_text_field_must_be_present_and_non_empty(field, empty):
    values = dict(ROW)
    if empty:
        values[field] = ""
    else:
        values.pop(field)
    with pytest.raises(dl.LedgerError) as error:
        dl.parse(_render(values))
    message = str(error.value)
    assert "row 1" in message and field in message


def test_an_unknown_field_is_refused_with_row_and_field():
    values = {**ROW, "mystery": "x"}
    with pytest.raises(dl.LedgerError) as error:
        dl.parse(_render(values))
    message = str(error.value)
    assert "row 1" in message and "mystery" in message


def test_a_missing_required_field_is_refused_with_row_and_field():
    values = dict(ROW)
    values.pop("departure")
    with pytest.raises(dl.LedgerError) as error:
        dl.parse(_render(values))
    message = str(error.value)
    assert "row 1" in message and "departure" in message


def test_a_restamp_needs_a_digest_and_a_reason():
    restamp = '[[row.restamps]]\ndigest = "sha256:cccc"\n'
    with pytest.raises(dl.LedgerError) as error:
        dl.parse(_render(ROW, restamp))
    message = str(error.value)
    assert "row 1" in message and "restamps" in message and "reason" in message


def test_duplicate_pair_and_departure_is_refused_but_different_departures_load():
    first = _render({**ROW, "pair_id": "p", "departure": "same"})
    same = _render({**ROW, "pair_id": "p", "departure": "same"})
    with pytest.raises(dl.LedgerError) as error:
        dl.parse(first + same)
    message = str(error.value)
    assert "row 2" in message and "departure" in message and "duplicate" in message
    other = _render({**ROW, "pair_id": "p", "departure": "other"})
    ledger = dl.parse(first + other)
    assert len(ledger.rows_for("p")) == 2


def test_unmeasured_is_accepted_and_counted():
    two = _render({**ROW, "pair_id": "a", "departure": "one", "measured_consequence": "unmeasured"}) + _render(
        {**ROW, "pair_id": "a", "departure": "two", "measured_consequence": "measured: 1e-9"}
    )
    ledger = dl.parse(two)
    assert ledger.unmeasured == 1
    assert ledger.rows[1].measured_consequence == "measured: 1e-9"


def test_the_version_is_the_first_16_digits_of_the_file_digest_and_changes_with_every_edit():
    first = "# one\n"
    second = "# two\n"
    ledger_one = dl.parse(first)
    ledger_two = dl.parse(second)
    assert ledger_one.version == "sha256:" + hashlib.sha256(first.encode()).hexdigest()[:16]
    assert ledger_one.version != ledger_two.version


def test_an_old_version_is_found_in_the_history(tmp_path):
    package = ledger_package.build(tmp_path / "base")
    first = package.ledger
    path = package.ledger_path
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n# a later edit\n", encoding="utf-8")
    git(package.root, "add", "-A")
    git(package.root, "commit", "-q", "-m", "second")
    later = dl.load(path, root=package.root)
    assert later.version != first.version
    found = later.at_version(first.version)
    assert found.version == first.version
    assert found.rows == first.rows
    assert found.unmeasured == 2
    rows = found.rows_for("pair-a")
    assert len(rows) == 1 and rows[0].reason == "the product wanted a scale, not an offset"
    assert later.at_version(later.version) is later
    with pytest.raises(dl.LedgerError, match="not in the history"):
        later.at_version("sha256:0000000000000000")


def test_without_a_history_the_lookup_says_so(tmp_path):
    path = tmp_path / "divergence_ledger.toml"
    path.write_text("# one\n", encoding="utf-8")
    ledger = dl.load(path)
    with pytest.raises(dl.LedgerError, match="no git history"):
        ledger.at_version("sha256:0000000000000000")


def test_lagging_options_names_a_stale_version_or_a_relation(package, tmp_path):
    assert dl.lagging_options(package.registry, package.ledger) == ()

    edited = dl.parse(
        package.ledger_path.read_text(encoding="utf-8") + "\n# later edit\n",
        path=package.ledger_path,
        root=package.root,
    )
    assert dl.lagging_options(package.registry, edited) == ("choose_a=legacy_a", "choose_b=legacy_b")

    source = package.registry_path.read_text(encoding="utf-8")
    stale = tmp_path / "stale.yaml"
    stale.write_text(source.replace(package.ledger.version, "sha256:0000000000000000"), encoding="utf-8")
    assert dl.lagging_options(load_registry(stale), package.ledger) == (
        "choose_a=legacy_a",
        "choose_b=legacy_b",
    )

    wrong = tmp_path / "wrong.yaml"
    wrong.write_text(source.replace("relation: not_compared", "relation: exact", 1), encoding="utf-8")
    assert dl.lagging_options(load_registry(wrong), package.ledger) == ("choose_a=legacy_a",)


@pytest.fixture
def package(tmp_path):
    return ledger_package.build(tmp_path / "base")
