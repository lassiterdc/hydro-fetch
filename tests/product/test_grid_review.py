"""Review checks of the shared parts: values that pass a one-sided comparison, and the two new types."""

from __future__ import annotations

import pickle

import pytest

from hydro_fetch.failures import ConfigurationError, Problem
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import RegistryError, load_registry

NAN = float("nan")


@pytest.mark.parametrize(
    ("changes", "where"),
    [({"x": (NAN, 1.0)}, "x"), ({"y": (0.0, NAN)}, "y"), ({"nx": NAN}, "nx"), ({"ny": NAN}, "ny")],
)
def test_a_grid_refuses_a_value_that_is_not_a_number(changes, where):
    fields = {"crs": "EPSG:4326", "x": (0.0, 1.0), "y": (0.0, 1.0), "nx": 1, "ny": 1, **changes}
    with pytest.raises(ConfigurationError) as refused:
        Grid(**fields)
    assert [problem.where for problem in refused.value.problems] == [where]


def test_a_dataset_without_a_quantity_is_refused_with_its_entry(tmp_path):
    path = tmp_path / "options.yaml"
    path.write_text(
        "decisions: {}\ndatasets:\n"
        "  z: {state: supported, quantities: {}, classes: [grid], axes: [valid_time], arose: observed}\n",
        encoding="utf-8",
    )
    with pytest.raises(RegistryError, match="datasets.z"):
        load_registry(path)


def test_a_configuration_error_survives_a_process_boundary():
    error = ConfigurationError([Problem("crs", "the coordinate system is empty", "")])
    received = pickle.loads(pickle.dumps(error))
    assert received.problems == error.problems
    assert str(received) == str(error)
