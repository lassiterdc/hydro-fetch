"""The checks over the committed records of this repository."""

from __future__ import annotations

import warnings
from pathlib import Path

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store, register_checks, retrofit_surface

ROOT = Path(__file__).resolve().parents[2]


def test_real_tree():
    checks = [
        cr.CORPUS_CHECK,
        *retrofit_surface.checks(),
        extraction_store.STORE_CHECK,
        register_checks.REGISTER_CHECK,
    ]
    results = cr.run_checks(ROOT, checks)
    failed = []
    for check in checks:
        result = results[check.name]
        print(check.name, result)
        if isinstance(result, cr.NotMeasured) and check.may_be_unmeasured:
            warnings.warn(f"{check.name}: not measured, {result.absent} is absent", stacklevel=1)
        elif not isinstance(result, cr.Clean):
            failed.append(f"{check.name}: {result}")
    assert not failed, "\n".join(failed)
