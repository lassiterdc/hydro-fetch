"""`--check-stores` on a store whose days are spread over several products."""

from __future__ import annotations

from pathlib import Path

import pytest

from .test_check_stores import ALL_DAYS, project_data, run, verdict_of, write_estate
from .test_verdict import data, files_listing, registry, resolved, store  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def test_no_remedy_is_printed_for_a_store_that_holds_every_day(tmp_path: Path, registry, capsys):  # noqa: F811
    """A store extended in two steps holds all days, so the reader is not told to extend or remake it."""
    files = files_listing()
    made = tmp_path / "made"
    for name, first, last in (("early", "2024-06-10", "2024-06-12"), ("late", "2024-06-13", "2024-06-14")):
        store(made, resolved(tmp_path / name, registry, data(first, last), files), files, name=name)

    stores = {"raw": ("raw-retrieval", tmp_path / "raw"), "made": ("derived", made)}
    estate = write_estate(tmp_path, project_data(), stores)
    assert run(tmp_path / "r", estate, files, "--check-stores")[0] == 0

    found = verdict_of(capsys.readouterr().out, "made")
    assert f"days held: {ALL_DAYS}" in found and "days missing: none" in found
    assert "differs in" not in found, found
