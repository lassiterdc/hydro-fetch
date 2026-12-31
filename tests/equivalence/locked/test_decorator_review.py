"""Reviewer's tests of the decorator: ways a test could pass, or fail for another item's sake."""

from __future__ import annotations

import numpy as np
import pytest

from hydro_fetch.equivalence import failure_report as fr
from hydro_fetch.equivalence import rulings

from .test_decorator import SOURCE, B, _key, _repo, _ruling, _run


def test_a_ruling_on_another_existing_item_is_not_refused(tmp_path):
    other = _ruling(item=f"{B}:1-1", output="y", decision="kept")
    root, key = _repo(tmp_path, rulings_text=other)
    _run(root, lambda inputs: {"y": 2}, key=key)


def test_a_ruling_on_an_item_that_does_not_exist_is_refused(tmp_path):
    root, key = _repo(tmp_path, rulings_text=_ruling(item=f"{B}:7-9", output="y"))
    with pytest.raises(rulings.RulingError, match="item"):
        _run(root, lambda inputs: {"y": 2}, key=key)


def test_an_output_with_nothing_compared_does_not_pass(tmp_path):
    root, key = _repo(tmp_path)

    def picker(namespace):
        return {"y": np.array([np.nan])}

    with pytest.raises(fr.EquivalenceError):
        _run(root, lambda inputs: {"y": np.array([np.nan])}, key=key, picker=picker)


def test_no_named_output_does_not_pass_a_raising_new_side(tmp_path):
    root, key = _repo(tmp_path)

    def raising(inputs):
        raise ValueError("boom")

    with pytest.raises(fr.EquivalenceError):
        _run(root, raising, key=key, picker=lambda namespace: {})


def test_a_passed_comparator_cannot_excuse_a_difference_on_an_exact_output(tmp_path):
    root, key = _repo(tmp_path, SOURCE)
    assert key == _key(SOURCE)
    with pytest.raises(fr.NewWrongError):
        _run(root, lambda inputs: {"y": 99}, key=key, compare=lambda old, new: True)
