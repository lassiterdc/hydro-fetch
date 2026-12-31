"""The checks over the committed records of this repository."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store, register_checks, retrofit_surface

ROOT = Path(__file__).resolve().parents[2]


CHECKS = [
    cr.CORPUS_CHECK,
    *retrofit_surface.checks(),
    extraction_store.STORE_CHECK,
    register_checks.REGISTER_CHECK,
]


@pytest.fixture(scope="module")
def results():
    return cr.run_checks(ROOT, CHECKS)


@pytest.mark.parametrize("check", CHECKS, ids=lambda check: check.name)
def test_real_tree(check, results):
    result = results[check.name]
    print(check.name, result)
    if isinstance(result, cr.NotMeasured) and check.may_be_unmeasured:
        pytest.skip(f"{check.name}: not measured, {result.absent} is absent")
    assert isinstance(result, cr.Clean), f"{check.name}: {result}"
