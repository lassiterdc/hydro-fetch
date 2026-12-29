"""Tests for measuring an item's operation class from the calls its reachable code makes."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import operation_class as oc

from ._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"
B = f"{LEGACY}/b.py"

TABLE = """\
values = ["numpy.nan"]

[functions]
"numpy.mean" = "reduction"
"numpy.sum" = "reduction"
"numpy.where" = "elementwise"
"numpy.interp" = "resampling"

[methods]
mean = "reduction"
sum = "reduction"
where = "elementwise"
interp = "resampling"
"""


def _prepare(loaded):
    return {}, {}


def _declare(item, supporting=(), adapted=False):
    return lr.lift(item, supporting=supporting, adapted=adapted)(_prepare)


def _keys(files):
    return [f"{path}:1-{len(source.splitlines())}" for path, source in files.items()]


def _repo(tmp_path, files, table=TABLE, keys=None):
    root = make_repo(tmp_path, {**files, oc.CALL_CLASSES: table})
    es.write(root, keys if keys is not None else _keys(files))
    return root


def _measure(root, item, supporting=(), picker=None, adapted=False):
    return oc.measure(root, _declare(item, supporting=supporting, adapted=adapted), picker or pick_none)


def _steps(result):
    return [(step.path, step.line, step.call, step.operation_class) for step in result.steps]


def pick_none(namespace):
    return {}


def pick_y(namespace):
    return {"y": namespace["y"]}


def pick_total(namespace):
    return {"y": namespace["total"]([1, 2])}


def test_a_reduction_in_a_helper_that_is_never_called_is_not_listed(tmp_path):
    source = "import numpy as np\n\ndef unused():\n    return np.mean(x)\n\ny = np.where(x, 1, 0)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-6", picker=pick_y)

    assert result.operation_class == "elementwise"
    assert _steps(result) == [(A, 6, "numpy.where", "elementwise")]
    assert result.unknown_calls == ()


def test_a_nested_helper_that_is_never_called_is_not_followed(tmp_path):
    source = (
        "import numpy as np\n"
        "\n"
        "def outer():\n"
        "    def unused():\n"
        "        return np.mean(x)\n"
        "    return np.where(x, 1, 0)\n"
        "\n"
        "y = outer()\n"
    )
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-8")

    assert result.operation_class == "elementwise"
    assert _steps(result) == [(A, 6, "numpy.where", "elementwise")]


def test_a_called_helper_is_followed_into_a_supporting_text(tmp_path):
    helper = "import numpy as np\n\ndef average(v):\n    return np.mean(v)\n"
    item = "y = average(x)\n"
    root = _repo(tmp_path, {B: helper, A: item})

    result = _measure(root, f"{A}:1-1", supporting=(f"{B}:1-4",))

    assert result.operation_class == "reduction"
    assert _steps(result) == [(B, 4, "numpy.mean", "reduction")]
    assert result.unknown_calls == ()


def test_two_helpers_with_one_name_in_two_files_stay_apart(tmp_path):
    other = (
        "import numpy as np\n"
        "\n"
        "def helper():\n"
        "    return np.sum(x)\n"
        "\n"
        "def calculate():\n"
        "    return helper()\n"
        "\n"
        "first = calculate()\n"
    )
    item_source = (
        "import numpy as np\n"
        "\n"
        "def helper():\n"
        "    return np.mean(x)\n"
        "\n"
        "def run():\n"
        "    return helper()\n"
        "\n"
        "second = run()\n"
    )
    root = _repo(tmp_path, {B: other, A: item_source})

    result = _measure(root, f"{A}:1-9", supporting=(f"{B}:1-9",))

    assert result.operation_class == "reduction"
    assert _steps(result) == [
        (A, 4, "numpy.mean", "reduction"),
        (B, 4, "numpy.sum", "reduction"),
    ]


def test_an_unknown_reachable_call_is_reported(tmp_path):
    source = "import numpy as np\n\ny = mystery(np.mean(x))\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-3")

    assert result.operation_class == "mixed"
    assert _steps(result) == [(A, 3, "numpy.mean", "reduction")]
    assert [(call.path, call.line, call.call) for call in result.unknown_calls] == [(A, 3, "mystery")]


def test_an_unknown_reachable_method_call_is_reported(tmp_path):
    source = "def one():\n    return x.mystery()\n\ny = one()\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-4")

    assert result.operation_class == "mixed"
    assert [(call.path, call.line, call.call) for call in result.unknown_calls] == [(A, 2, "mystery")]


def test_the_functions_the_picker_calls_are_where_the_measurement_starts(tmp_path):
    source = "import numpy as np\n\ndef total(v):\n    return np.sum(v)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-4", picker=pick_total)

    assert result.operation_class == "reduction"
    assert _steps(result) == [(A, 4, "numpy.sum", "reduction")]

    unseeded = _measure(root, f"{A}:1-4", picker=pick_none)
    assert unseeded.operation_class == "elementwise"
    assert unseeded.steps == ()


def test_a_reduction_with_a_resampling_is_mixed(tmp_path):
    source = "import numpy as np\n\ny = np.mean(np.interp(x, xp, fp))\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-3")

    assert result.operation_class == "mixed"
    assert result.unknown_calls == ()
    assert _steps(result) == [
        (A, 3, "numpy.interp", "resampling"),
        (A, 3, "numpy.mean", "reduction"),
    ]


def test_a_resampling_alone_is_resampling(tmp_path):
    source = "from numpy import interp\ny = interp(x, xp, fp)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-2")

    assert result.operation_class == "resampling"
    assert _steps(result) == [(A, 2, "numpy.interp", "resampling")]


def test_functions_look_up_full_dotted_name_and_methods_method_name(tmp_path):
    source = "import numpy as np\nfrom numpy import mean as average\n\na = np.mean(x)\nb = average(x)\nc = x.sum()\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-6")

    assert result.operation_class == "reduction"
    assert _steps(result) == [
        (A, 4, "numpy.mean", "reduction"),
        (A, 5, "numpy.mean", "reduction"),
        (A, 6, "sum", "reduction"),
    ]


def test_a_method_is_not_classified_by_a_function_of_the_same_name(tmp_path):
    table = '[functions]\n"numpy.mean" = "reduction"\n\n[methods]\n'
    source = "x.mean()\n"
    root = _repo(tmp_path, {A: source}, table=table)

    result = _measure(root, f"{A}:1-1")

    assert result.operation_class == "mixed"
    assert [(call.line, call.call) for call in result.unknown_calls] == [(1, "mean")]


def test_the_adapted_copy_is_what_gets_measured(tmp_path):
    source = "import numpy as np\ny = np.mean(x)\n"
    root = _repo(tmp_path, {A: source})
    folder = root / es.STORE / A
    adapted = "import numpy as np\ny = np.sum(x)\n"
    (folder / "1-2.adapted.txt").write_text(adapted)
    (folder / "1-2.diff").write_text(lr.adapted_diff(source, adapted))

    live = _measure(root, f"{A}:1-2", adapted=True)
    stored = _measure(root, f"{A}:1-2")

    assert _steps(live) == [(A, 2, "numpy.sum", "reduction")]
    assert _steps(stored) == [(A, 2, "numpy.mean", "reduction")]


def test_reported_lines_are_the_legacy_file_lines(tmp_path):
    source = "import numpy as np\n\ny = np.mean(x)\n"
    root = _repo(tmp_path, {A: source}, keys=[f"{A}:1-1", f"{A}:3-3"])

    result = _measure(root, f"{A}:3-3", supporting=(f"{A}:1-1",))

    assert _steps(result) == [(A, 3, "numpy.mean", "reduction")]


def test_a_table_entry_has_one_of_the_three_classes(tmp_path):
    path = tmp_path / "classes.toml"
    path.write_text('[functions]\n"numpy.mean" = "mixed"\n')

    with pytest.raises(ValueError, match="mixed"):
        oc.load_table(path)


@pytest.mark.parametrize("builtin", ["sum", "max", "min", "any", "all"])
def test_a_reducing_builtin_is_reduction(tmp_path, builtin):
    source = f"y = {builtin}(x)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-1")

    assert result.operation_class == "reduction"
    assert _steps(result) == [(A, 1, builtin, "reduction")]


@pytest.mark.parametrize("call", ["xr.apply_ufunc(average, x)", "xr.apply_ufunc(np.mean, x)"])
def test_a_function_passed_as_a_value_is_followed_or_classified(tmp_path, call):
    table = '[functions]\n"numpy.mean" = "reduction"\n"xarray.apply_ufunc" = "elementwise"\n'
    source = f"import numpy as np\nimport xarray as xr\n\ndef average(v):\n    return np.mean(v)\n\ny = {call}\n"
    root = _repo(tmp_path, {A: source}, table=table)

    result = _measure(root, f"{A}:1-7")

    assert result.operation_class == "reduction"
    assert ("numpy.mean", "reduction") in [(step.call, step.operation_class) for step in result.steps]


def test_a_lambda_passed_as_a_value_is_an_unknown_call(tmp_path):
    source = "import numpy as np\n\ny = map(lambda v: np.mean(v), x)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-3")

    assert result.operation_class == "mixed"
    assert [(call.line, call.call) for call in result.unknown_calls] == [(3, "lambda")]
    assert _steps(result) == [(A, 3, "numpy.mean", "reduction")]


def test_a_supporting_text_statement_runs_before_the_item(tmp_path):
    helper = "import numpy as np\ngrid = np.interp(x, xp, fp)\n"
    item = "y = np.mean(grid)\n"
    root = _repo(tmp_path, {B: helper, A: item})

    result = _measure(root, f"{A}:1-1", supporting=(f"{B}:1-2",))

    assert result.operation_class == "mixed"
    assert _steps(result) == [
        (A, 1, "numpy.mean", "reduction"),
        (B, 2, "numpy.interp", "resampling"),
    ]


def test_a_library_value_that_is_not_called_is_not_an_unknown_call(tmp_path):
    source = "import numpy as np\ny = np.where(x, np.nan, 0)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-2")

    assert result.unknown_calls == ()
    assert result.operation_class == "elementwise"
    assert _steps(result) == [(A, 2, "numpy.where", "elementwise")]


def test_a_parameter_or_variable_named_like_a_builtin_shadows_it(tmp_path):
    parameter = "import numpy as np\ndef bound(v, min, max):\n    return np.where(v, min, max)\ny = bound(x, 0, 1)\n"
    root = _repo(tmp_path, {A: parameter})

    result = _measure(root, f"{A}:1-4")

    assert result.operation_class == "elementwise"
    assert [(step.call, step.operation_class) for step in result.steps] == [("numpy.where", "elementwise")]

    assigned = "max = 5\ny = np.where(x, max, 0)\n"
    other = _repo(tmp_path / "assigned", {A: assigned})
    result = _measure(other, f"{A}:1-2")
    assert result.operation_class == "elementwise"


def test_an_assignment_replaces_a_function_binding(tmp_path):
    source = "import numpy as np\ndef pick(v):\n    return np.mean(v)\npick = np.where\ny = pick(x)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-5")

    assert "numpy.mean" not in [step.call for step in result.steps]
    assert "numpy.where" in [step.call for step in result.steps]


def test_a_call_of_a_variable_bound_by_assignment_is_unknown(tmp_path):
    source = "import numpy as np\ndef pick(v):\n    return np.mean(v)\npick = 5\ny = pick(x)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-5")

    assert result.operation_class == "mixed"
    assert ("numpy.mean", "reduction") not in [(step.call, step.operation_class) for step in result.steps]
    assert [(call.line, call.call) for call in result.unknown_calls] == [(5, "pick")]


def test_a_passed_library_function_missing_from_the_table_is_an_unknown_call(tmp_path):
    source = "import numpy as np\nimport xarray as xr\ny = xr.apply_ufunc(np.cumsum, x)\n"
    table = 'values = ["numpy.nan"]\n[functions]\n"xarray.apply_ufunc" = "elementwise"\n[methods]\n'
    root = _repo(tmp_path, {A: source}, table=table)

    result = _measure(root, f"{A}:1-3")

    assert result.operation_class == "mixed"
    assert [(call.line, call.call) for call in result.unknown_calls] == [(3, "numpy.cumsum")]


def test_a_known_value_passed_as_an_argument_is_not_an_unknown_call(tmp_path):
    source = "import numpy as np\ny = np.where(x, np.nan, 0)\n"
    root = _repo(tmp_path, {A: source})

    result = _measure(root, f"{A}:1-2")

    assert result.unknown_calls == ()
    assert result.operation_class == "elementwise"


def test_the_committed_table_loads():
    table = oc.load_table(Path(__file__).resolve().parents[2] / oc.CALL_CLASSES)

    assert table.functions and table.methods and table.values
    assert set(table.functions.values()) <= set(oc.CLASSES)
    assert set(table.methods.values()) <= set(oc.CLASSES)
