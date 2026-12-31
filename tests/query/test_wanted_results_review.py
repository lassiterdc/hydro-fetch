"""Review cases of wanted results: derived refusals and the digest of a table of named periods."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import Registry
from hydro_fetch.query.request import resolve_request
from tests.query.test_request import listing
from tests.query.test_wanted_results import ENTRIES, fetch, group, level, load, pair, registry, wanted

__all__ = ["registry"]

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def test_an_entry_the_registry_refuses_gives_no_second_refusal_from_its_results(tmp_path: Path, registry: Registry):
    bad = level("NAVD88")
    del bad["datum"]
    data = fetch(pair("navd", "bad", "mean"), entries={"navd": ENTRIES["navd"], "bad": bad})

    with pytest.raises(ConfigurationError) as caught:
        load(tmp_path, data, registry)

    assert [item.where for item in caught.value.problems] == ["products.bad.datum"]


def test_the_digest_of_a_table_is_that_of_the_content_written_beside_it(tmp_path: Path, registry: Registry):
    folder = tmp_path / "estate" / "demo" / "demo"
    folder.mkdir(parents=True)
    tables = {
        name: f"periods:\n  - {{name: {name}, start: 2024-06-10, end: 2024-06-11}}\n" for name in ("before", "after")
    }
    (folder / "storms.yaml").write_text(tables["before"], encoding="utf-8")
    stated = group({"value": "rain"}, "wet_days", periods={"table": "storms.yaml"})
    project = load(tmp_path, fetch(stated), registry)
    (folder / "storms.yaml").write_text(tables["after"], encoding="utf-8")

    request = resolve_request(project, [listing("gauges")], registry=registry)

    [written] = wanted(request)[0]["periods"]
    [row] = written["periods"]
    assert written["digest"] == hashlib.sha256(tables[row["name"]].encode()).hexdigest()


def test_a_period_named_by_a_date_is_written_as_it_was_loaded(tmp_path: Path, registry: Registry):
    folder = tmp_path / "estate" / "demo" / "demo"
    folder.mkdir(parents=True)
    table = "periods:\n  - {name: 2024-06-10, start: 2024-06-10, end: 2024-06-11}\n"
    (folder / "storms.yaml").write_text(table, encoding="utf-8")
    stated = group({"value": "rain"}, "wet_days", periods={"table": "storms.yaml"})
    project = load(tmp_path, fetch(stated), registry)

    request = resolve_request(project, [listing("gauges")], registry=registry)

    [written] = wanted(request)[0]["periods"]
    assert [row["name"] for row in written["periods"]] == ["2024-06-10"]
