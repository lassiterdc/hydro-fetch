"""Reviewer's tests for the lift in its three-part form."""

from __future__ import annotations

import inspect
import sys
import time
import types
from contextlib import suppress

import numpy as np
import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from ._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"


def pick_y(namespace):
    return {"y": namespace["y"]}


def test_a_decorated_picker_asks_pytest_for_no_fixture(tmp_path):
    root = make_repo(tmp_path, {A: "y = 1\n"})
    cr.write_manifest(root)
    es.write(root, [f"{A}:1-1"])

    def prepare(loaded):
        return {}

    evidence = Evidence(
        A,
        1,
        1,
        label(RULE, cut_range(root, A, 1, 1)),
        "lifted",
        "elementwise",
        RejectedArms("add", ()),
        None,
        (),
    )

    @equivalence(evidence, lambda a, b: a == b, lr.lift(f"{A}:1-1")(prepare), lambda inputs: {"y": 1}, root=root)
    def decorated(namespace):
        return {"y": namespace["y"]}

    assert not inspect.signature(decorated).parameters


def test_a_stand_in_holds_when_the_picker_calls_a_legacy_function(tmp_path):
    root = make_repo(tmp_path, {A: "def f():\n    return time.time()\n"})
    es.write(root, [f"{A}:1-2"])
    original = time.time

    @lr.lift(f"{A}:1-2")
    def prepare(loaded):
        return {"time": time}, {"time.time": lambda: 42.0}

    def pick(namespace):
        return {"y": namespace["f"]()}

    assert lr.run_lift(root, prepare, pick).outputs == {"y": 42.0}
    assert time.time is original


@pytest.mark.parametrize("kind", [staticmethod, classmethod])
def test_a_stand_in_for_a_method_leaves_the_class_as_it_was(tmp_path, monkeypatch, kind):
    root = make_repo(tmp_path, {A: "y = 1\n"})
    es.write(root, [f"{A}:1-1"])
    owner = type("Owner", (), {"method": kind(lambda *args: 1)})
    module = types.ModuleType("review_probe")
    module.Owner = owner
    monkeypatch.setitem(sys.modules, "review_probe", module)
    original = owner.__dict__["method"]

    @lr.lift(f"{A}:1-1")
    def prepare(loaded):
        return {}, {"review_probe.Owner.method": len}

    lr.run_lift(root, prepare, pick_y)
    assert owner.__dict__["method"] is original


def _case_digest(root, values):
    def build(values, folder):
        return {}

    @lr.lift(f"{A}:1-1", cases={"only": lr.Case(values=values, build=build)})
    def prepare(loaded):
        return {}

    return lr.run_lift(root, prepare, pick_y).digests.case


def test_a_changed_mask_changes_the_case_digest(tmp_path):
    root = make_repo(tmp_path, {A: "y = 1\n"})
    es.write(root, [f"{A}:1-1"])

    def none_missing():
        return np.ma.array([1.0, 2.0], mask=[False, False])

    def one_missing():
        return np.ma.array([1.0, 2.0], mask=[False, True])

    with suppress(lr.LiftError):  # refusing a masked array as not plain also keeps two cases apart
        assert _case_digest(root, none_missing) != _case_digest(root, one_missing)


def test_a_numpy_float_value_has_a_form_that_no_numpy_release_changes():
    # numpy 1 prints this scalar as `1.0` and numpy 2 as `np.float64(1.0)`; the old and today locks differ
    assert "np." not in lr._plain_canonical(np.float64(1.0))
    assert "np." not in lr._plain_canonical(np.str_("a"))


def test_a_stand_in_for_a_property_is_gone_after_the_old_side(tmp_path, monkeypatch):
    root = make_repo(tmp_path, {A: "y = 1\n"})
    es.write(root, [f"{A}:1-1"])

    class Client:
        _url = "real"

        @property
        def url(self):
            return self._url

        @url.setter
        def url(self, value):
            self._url = value

    module = types.ModuleType("review_property_probe")
    module.client = Client()
    monkeypatch.setitem(sys.modules, "review_property_probe", module)

    @lr.lift(f"{A}:1-1")
    def prepare(loaded):
        return {}, {"review_property_probe.client.url": "stand-in"}

    lr.run_lift(root, prepare, pick_y)
    assert module.client.url == "real"


def test_a_changed_field_type_changes_the_case_digest(tmp_path):
    root = make_repo(tmp_path, {A: "y = 1\n"})
    es.write(root, [f"{A}:1-1"])

    def floats():
        return np.zeros(2, dtype=[("depth", "<f4")])

    def integers():
        return np.zeros(2, dtype=[("count", "<i4")])

    with suppress(lr.LiftError):  # refusing a structured array as not plain also keeps two cases apart
        assert _case_digest(root, floats) != _case_digest(root, integers)
