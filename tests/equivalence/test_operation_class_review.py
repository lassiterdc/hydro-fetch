"""Review cases for the operation class: the listed steps must be the ones the lift really runs."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import operation_class as oc

from .test_operation_class import A, B, _measure, _prepare, _repo, _steps

COMMITTED = (Path(__file__).resolve().parents[2] / oc.CALL_CLASSES).read_text(encoding="utf-8")


def _whole(source):
    return f"1-{len(source.splitlines())}"


@pytest.mark.parametrize("builtin", ["sum", "max", "min", "any", "all"])
def test_a_reducing_builtin_is_not_elementwise(tmp_path, builtin):
    source = f"y = {builtin}(x)\n"
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:1-1")

    assert result.operation_class != "elementwise"


@pytest.mark.parametrize(
    "call",
    ["xr.apply_ufunc(average, x)", "xr.apply_ufunc(np.mean, x)", "list(map(average, x))"],
)
def test_a_function_passed_as_an_argument_is_not_silently_dropped(tmp_path, call):
    source = f"import numpy as np\nimport xarray as xr\n\ndef average(v):\n    return np.mean(v)\n\ny = {call}\n"
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:{_whole(source)}")

    assert result.operation_class != "elementwise"


def test_a_helper_redefined_by_a_later_text_is_not_listed_from_the_earlier_one(tmp_path):
    earlier = (
        "def helper():\n    return float(np.interp(0.5, [0, 1], [0, 1]))\n\ndef calculate():\n    return helper()\n"
    )
    item = "def helper():\n    return float(np.mean([1.0]))\n\ny = calculate()\n"
    root = _repo(tmp_path, {B: f"import numpy as np\n{earlier}", A: item}, table=COMMITTED)
    supporting = (f"{B}:1-{len(earlier.splitlines()) + 1}",)

    declaration = lr.lift(f"{A}:{_whole(item)}", supporting=supporting)(_prepare)
    assert lr.run_lift(root, declaration, pick_result).outputs["y"] == 1.0  # the item's helper ran

    result = oc.measure(root, declaration, pick_result)

    assert [(step.path, step.call) for step in result.steps] == [(A, "numpy.mean")]


def pick_result(namespace):
    return {"y": namespace["y"]}


def test_a_statement_of_a_supporting_text_that_runs_is_listed(tmp_path):
    helper = "import numpy as np\ngrid = np.interp(x, xp, fp)\n"
    item = "y = np.mean(grid)\n"
    root = _repo(tmp_path, {B: helper, A: item}, table=COMMITTED)

    result = _measure(root, f"{A}:1-1", supporting=(f"{B}:1-2",))

    assert (B, 2, "numpy.interp", "resampling") in _steps(result)


def test_a_nested_helper_does_not_hide_the_module_helper_of_the_same_name(tmp_path):
    source = (
        "import numpy as np\n"
        "\n"
        "def helper(v):\n"
        "    return np.mean(v)\n"
        "\n"
        "def outer(v):\n"
        "    def helper(w):\n"
        "        return np.where(w, 1, 0)\n"
        "    return helper(v)\n"
        "\n"
        "a = outer(x)\n"
        "b = helper(x)\n"
    )
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:{_whole(source)}")

    assert (A, 4, "numpy.mean", "reduction") in _steps(result)


@pytest.mark.parametrize("constant", ["np.nan", "np.pi", "np.float32", "np.newaxis"])
def test_a_library_value_that_is_not_called_is_not_an_unknown_call(tmp_path, constant):
    source = f"import numpy as np\ny = np.where(x, {constant}, 0)\n"
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:1-2")

    assert result.unknown_calls == ()
    assert result.operation_class == "elementwise"


@pytest.mark.parametrize(
    "source",
    [
        "import numpy as np\ndef bound(v, min, max):\n    return np.clip(v, min, max)\ny = bound(x, 0, 1)\n",
        "import numpy as np\nmax = 5\ny = np.where(x, max, 0)\n",
    ],
)
def test_a_variable_named_like_a_builtin_is_not_a_reduction(tmp_path, source):
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:{_whole(source)}")

    assert result.operation_class == "elementwise"


def test_a_helper_replaced_by_an_assignment_is_not_listed(tmp_path):
    source = "import numpy as np\ndef pick(v):\n    return np.mean(v)\npick = np.ravel\ny = pick(x)\n"
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:1-5")

    assert "numpy.mean" not in [step.call for step in result.steps]


@pytest.mark.parametrize(
    "source, dotted",
    [
        ("import numpy as np\nimport xarray as xr\ny = xr.apply_ufunc(np.cumsum, x)\n", "numpy.cumsum"),
        ("from scipy.ndimage import zoom\ny = list(map(zoom, x))\n", "scipy.ndimage.zoom"),
    ],
)
def test_a_passed_library_function_the_table_does_not_list_is_reported(tmp_path, source, dotted):
    root = _repo(tmp_path, {A: source}, table=COMMITTED)

    result = _measure(root, f"{A}:{_whole(source)}")

    assert dotted in [call.call for call in result.unknown_calls]
    assert result.operation_class == "mixed"
