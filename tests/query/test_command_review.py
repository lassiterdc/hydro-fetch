"""Review checks of the preserved methods and of the command, on cases the chunk's own tests leave out."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hydro_fetch.equivalence import method_pairs
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import Registry
from hydro_fetch.query import command, request
from hydro_fetch.query.request import read_request

from .test_command import arguments, coverage, with_stores, write_estate
from .test_preserved import PAIRS, registry, resolve, two_entries  # noqa: F401 (registry is a fixture)
from .test_request import entry, fetch, registry_with

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def _fill_request(tmp_path: Path, found: Registry, step: dict[str, str]):
    return resolve(tmp_path, fetch(products={"rain": entry(steps=[step])}), found)


def test_a_step_that_leaves_out_its_option_is_replaced_through_the_default(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
):
    current = registry.decisions["fill"].options["missing"].implementation
    monkeypatch.setattr(method_pairs, "load_pairs", lambda: (method_pairs.Pair("pair-d", current, PAIRS[1].legacy),))

    made = _fill_request(tmp_path, registry, {"decision": "fill"})

    assert [step.option for step in made.steps("rain")] == ["old_b"]
    assert made.document["products"]["ledger"]["pairs"] == {"rain": ["pair-d"]}


def test_a_pair_with_only_a_stored_extraction_keeps_the_current_method_and_is_not_listed(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
):
    pair = method_pairs.Pair("pair-b", PAIRS[1].current, "_old_code/file.py:1-2")
    monkeypatch.setattr(method_pairs, "load_pairs", lambda: (pair,))

    made = _fill_request(tmp_path, registry, {"decision": "fill", "option": "new_b"})

    assert [step.option for step in made.steps("rain")] == ["new_b"]
    assert made.document["products"]["ledger"]["pairs"] == {"rain": []}


def test_a_preserved_request_narrowed_to_one_day_keeps_its_ledger_and_reads_back(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
):
    made = resolve(tmp_path, two_entries(), registry, settings={"pair-a": {"extra": 0.5}})
    narrowed = made.for_days(date(2024, 6, 11), date(2024, 6, 11))
    saved = tmp_path / "narrowed.json"
    narrowed.save(saved)

    back = read_request(saved)

    assert back.document["products"]["ledger"] == made.document["products"]["ledger"]
    assert back.steps("rain") == made.steps("rain")


def test_a_setting_the_preserved_option_does_not_declare_is_refused_with_its_entry(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
):
    with pytest.raises(ConfigurationError, match="entry 'rain', estimator=new_a.*unknown setting 'nobody'"):
        resolve(tmp_path, two_entries(), registry, settings={"pair-a": {"extra": 0.5, "nobody": 1}})


def test_an_output_in_a_folder_that_does_not_exist_ends_with_status_1_and_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    found = registry_with(tmp_path / "registry")
    monkeypatch.setattr(request, "load_registry", lambda: found)
    estate = write_estate(tmp_path, with_stores())
    output = tmp_path / "no_such_folder" / "request.json"

    assert command.main(arguments(estate, coverage(tmp_path), output)) == 1

    assert "cannot be saved" in capsys.readouterr().err
    assert not output.parent.exists()
