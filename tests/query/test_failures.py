"""The three errors of the package: exit statuses and one line per configuration problem."""

from __future__ import annotations

from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError, RetrievalError


def test_each_error_carries_its_exit_status():
    assert ConfigurationError([]).exit_status == 1
    assert RetrievalError("the source refused").exit_status == 2
    assert ProcessingError("outside the grid").exit_status == 3


def test_configuration_error_prints_one_line_for_each_problem():
    problems = [
        Problem("location.file", "the file does not exist", "/tmp/none.gpkg"),
        Problem("products.rain.datum", "a water level needs a datum", None),
    ]
    error = ConfigurationError(problems)
    lines = str(error).splitlines()
    assert len(lines) == len(problems)
    for line, problem in zip(lines, problems, strict=True):
        assert line.startswith(f"{problem.where}: ")
        assert problem.message in line
        assert repr(problem.value) in line
    assert error.problems == tuple(problems)


def test_processing_error_keeps_its_message():
    assert str(ProcessingError("the region does not overlap the grid")) == "the region does not overlap the grid"
