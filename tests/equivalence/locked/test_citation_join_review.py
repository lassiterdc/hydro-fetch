"""Reviewer's cases for the citation join: random draws that ``values()`` reaches indirectly (DR-11)."""

from __future__ import annotations

import functools

import numpy as np
from scipy import stats

from hydro_fetch.equivalence import citation_join as cj
from hydro_fetch.equivalence import corpus_record as cr

from .test_citation_join import KEY_A, _findings, _module, _repo


def _draw(size=3):
    return np.random.rand(size)


def test_a_draw_through_a_helper_of_the_corpus_module_is_reported(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_helper", KEY_A, values="return _helper()")
    target = root / cr.RECORDS / "corpus" / "fitness.py"
    target.write_text(
        target.read_text(encoding="utf-8") + "\n\ndef _helper():\n    return {'x': np.random.rand(3)}\n",
        encoding="utf-8",
    )
    assert "case 'default' values() uses a random generator" in _findings(root)


def test_a_draw_through_a_partial_is_reported():
    assert cj.uses_random_generator(functools.partial(_draw, 3))


def test_a_draw_from_a_distribution_is_reported():
    def values():
        return {"x": stats.norm.rvs(size=3)}

    assert cj.uses_random_generator(values)


def test_a_helper_that_draws_nothing_is_not_reported():
    def helper():
        return np.arange(3)

    def values():
        return {"x": helper()}

    assert not cj.uses_random_generator(values)
    assert not cj.uses_random_generator(functools.partial(np.arange, 3))


def test_a_helper_called_from_a_generator_expression_or_a_lambda_is_followed():
    def in_generator():
        return {"x": sum(_draw() for _ in range(3))}

    def in_lambda():
        return {"x": (lambda: _draw())()}

    assert cj.uses_random_generator(in_generator)
    assert cj.uses_random_generator(in_lambda)
