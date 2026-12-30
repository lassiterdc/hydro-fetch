"""The grid type: a valid grid, and every refusal collected into one error."""

from __future__ import annotations

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid


def test_a_grid_keeps_its_fields():
    grid = Grid("EPSG:4326", (-100.0, -90.0), (30.0, 40.0), 10, 10)
    assert (grid.crs, grid.x, grid.y, grid.nx, grid.ny) == ("EPSG:4326", (-100.0, -90.0), (30.0, 40.0), 10, 10)


@pytest.mark.parametrize(
    ("changes", "where", "value"),
    [
        ({"crs": ""}, "crs", ""),
        ({"crs": "   "}, "crs", "   "),
        ({"x": (2.0, 1.0)}, "x", (2.0, 1.0)),
        ({"y": (4.0, 3.0)}, "y", (4.0, 3.0)),
        ({"nx": 0}, "nx", 0),
        ({"ny": 0}, "ny", 0),
        ({"nx": -3}, "nx", -3),
    ],
)
def test_a_bad_field_is_refused_with_its_value(changes, where, value):
    fields = {"crs": "EPSG:4326", "x": (0.0, 1.0), "y": (0.0, 1.0), "nx": 1, "ny": 1, **changes}
    with pytest.raises(ConfigurationError) as refused:
        Grid(**fields)
    error = refused.value
    assert error.exit_status == 1
    assert [(problem.where, problem.value) for problem in error.problems] == [(where, value)]
    assert where in str(error)


def test_equal_outer_edges_are_refused():
    with pytest.raises(ConfigurationError) as refused:
        Grid("EPSG:4326", (1.0, 1.0), (0.0, 1.0), 1, 1)
    assert [problem.where for problem in refused.value.problems] == ["x"]


def test_every_problem_is_named_in_one_error():
    with pytest.raises(ConfigurationError) as refused:
        Grid("", (2, 1), (4, 3), 0, 0)
    error = refused.value
    assert error.exit_status == 1
    assert {problem.where for problem in error.problems} == {"crs", "x", "y", "nx", "ny"}
    lines = str(error).splitlines()
    assert len(lines) == 5
    for problem in error.problems:
        assert problem.where in str(error)
        assert repr(problem.value) in str(error)
