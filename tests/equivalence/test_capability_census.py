from __future__ import annotations

from hydro_fetch.equivalence.capability_census import census
from hydro_fetch.equivalence.corpus_record import Void


def test_reports_unclaimed_items_and_empty_capabilities():
    result = census(["a:1-1", "a:2-2", "a:3-3"], {"sum": ["a:1-1"], "mean": ["b:1-1"]}, {"a:2-2": "discard"})
    assert (result.unclaimed, result.empty, result.read) == (("a:3-3",), ("mean",), 3)


def test_no_declaration_is_void():
    assert isinstance(census(["a:1-1"], {}, {}), Void)
