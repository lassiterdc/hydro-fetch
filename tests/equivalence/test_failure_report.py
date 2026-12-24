from __future__ import annotations

import itertools

from hydro_fetch.equivalence import failure_report as fr


def expected(subject, singular, stored, independent, new, ruling):
    if not subject:
        return "VOID"
    if not singular:
        return "REFERENCE-CHOICE"
    if stored in (fr.DIFFERS_MOVED, fr.DIFFERS_SAME):
        return {fr.DIFFERS_MOVED: "ENVIRONMENT-DRIFT", fr.DIFFERS_SAME: "ORACLE-UNSTABLE"}[stored]
    if independent == fr.DIFFERS:
        return "LIFT-WRONG"
    return {
        fr.AGREES: None,
        fr.MISSING: "NEW-WRONG",
        fr.DIFFERS: {None: "NEW-WRONG", fr.NOT_OWED: "OLD-WRONG", fr.OWED: "OLD-WRONG-PRESERVED"}[ruling],
    }[new]


def test_table_holds_for_every_combination():
    for combination in itertools.product(*fr.ANSWERS.values()):
        outcome = fr.classify(fr.Answers(*combination))
        assert (outcome and outcome.name) == expected(*combination), combination


def test_party_only_on_blame_and_error_types_differ():
    for name in ("VOID", "REFERENCE-CHOICE", "ENVIRONMENT-DRIFT", "ORACLE-UNSTABLE"):
        assert not hasattr(fr.Outcome(name), "party")
    assert not hasattr(fr.void("x"), "party")
    assert len(set(fr.ERRORS.values())) == len(fr.ERRORS)
