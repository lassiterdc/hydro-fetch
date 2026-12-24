from __future__ import annotations

import unittest

import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import failure_report as fr
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import OldSide
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from ._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"


@pytest.fixture
def root(tmp_path):
    repo = make_repo(tmp_path, {A: "x = 1\n", f"{LEGACY}/b.py": "y = 1\n"})
    cr.write_manifest(repo)
    return repo


def fields(root, **changes):
    values = {
        "path": A,
        "start_line": 1,
        "end_line": 1,
        "segment_digest": label(RULE, cut_range(root, A, 1, 1)),
        "extraction_method": "lifted",
        "operation_class": "elementwise",
        "rejected_arms": RejectedArms("add"),
        "reference_value": None,
        "known_limits": (),
    }
    return {**values, **changes}


class Stored:
    def __init__(self, value, environment="same", digest="d", independent=None):
        self.value, self.environment, self.declaration_digest = value, environment, digest
        self.independent = independent

    def agrees(self, value):
        return value == self.value


def run(root, new, evidence=None, old=None, reshape=lambda v: v, verdicts=None, **kwargs):
    old = old if old is not None else OldSide([1], lambda: {"n": [1]}, "d")

    @equivalence(Evidence(**(evidence or fields(root))), lambda a, b: a == b, verdicts, root=root, **kwargs)
    def test_case():
        return old, new, reshape

    test_case()


def test_evidence_refusals(root):
    with pytest.raises(TypeError):
        Evidence(**{name: v for name, v in fields(root).items() if name != "operation_class"})
    with pytest.raises(ValueError):
        Evidence(**fields(root, operation_class="other"))
    with pytest.raises(ValueError):
        Evidence(**fields(root, known_limits=("other",)))
    with pytest.raises(ValueError, match="not an item"):
        run(root, lambda n: [1], evidence=fields(root, end_line=2))


def test_a_mistyped_other_version_or_value_is_refused_at_load(root):
    with pytest.raises(ValueError, match="tuple"):
        RejectedArms("add", f"{LEGACY}/b.py:1-1")
    with pytest.raises(ValueError, match="not an item"):
        run(root, lambda n: [1], evidence=fields(root, rejected_arms=RejectedArms("add", (f"{LEGACY}/b.py:1-9",))))
    with pytest.raises(ValueError, match="stored value"):
        Evidence(**fields(root, reference_value=3.14))
    with pytest.raises(ValueError, match="independent"):
        Evidence(**fields(root, reference_value=Stored([1], independent=3.14)))


def test_mark_accepts_only_new_code_wrong(root):
    def missing(inputs):
        from hydro_fetch import not_yet  # noqa: F401

    def library(inputs):
        import not_a_library  # noqa: F401

    for new in (missing, lambda n: [2]):
        with pytest.raises(fr.NewWrongError):
            run(root, new)
    run(root, lambda n: n["n"])
    void_cases = [
        {"new": lambda n: [1], "evidence": fields(root, segment_digest="bad")},
        {"new": library},
        {"new": lambda n: [1], "old": OldSide([1], lambda: 1 / 0, "d")},
        {"new": lambda n: [1], "reshape": lambda v: v.nope},
        {"new": lambda n: [1], "evidence": fields(root, reference_value=Stored([1], digest="other"))},
    ]
    for case in void_cases:
        with pytest.raises(fr.VoidError):
            run(root, **case)


def test_isolate_inputs_and_old_value(root):
    shared = [1]
    old = OldSide(shared, lambda: {"n": [1]}, "d")

    def edits_old(inputs):
        shared.append(2)
        return shared

    with pytest.raises(fr.NewWrongError):
        run(root, edits_old, old=old)

    def edits_inputs(inputs):
        inputs["n"].append(2)
        return inputs["n"]

    with pytest.raises(fr.NewWrongError):
        run(root, edits_inputs)


def test_other_versions_skip_until_ruled_out(root):
    evidence = fields(root, rejected_arms=RejectedArms("add", (f"{LEGACY}/b.py:1-1",)))
    for verdicts in (None, {f"{LEGACY}/b.py:1-1": "scope-in"}):
        with pytest.raises(unittest.SkipTest, match="b.py:1-1"):
            run(root, lambda n: 1 / 0, evidence=evidence, verdicts=verdicts)
    run(root, lambda n: [1], evidence=evidence, verdicts={f"{LEGACY}/b.py:1-1": "discard"})


def test_independent_value_against_the_lift(root):
    for environment, error in (("same", fr.LiftWrongError), ("moved", None), ("uncharacterized", None)):
        stored = Stored([1], independent=Stored([9], environment))
        evidence = fields(root, reference_value=stored)
        if error:
            with pytest.raises(error):
                run(root, lambda n: [1], evidence=evidence)
        else:
            run(root, lambda n: [1], evidence=evidence)
    with pytest.raises(fr.EnvironmentDriftError):
        run(root, lambda n: [1], evidence=fields(root, reference_value=Stored([9], "moved")))
