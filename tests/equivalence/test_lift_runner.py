from __future__ import annotations

import ast
import os

import pytest

from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr

from ._support import LEGACY, make_repo, write

A = f"{LEGACY}/a.py"


def _repo(tmp_path, source, names=None):
    whole = f"{A}:1-{len(source.splitlines())}"
    root = make_repo(tmp_path, {A: source})
    es.write(root, names or [whole])
    return root, whole


@pytest.mark.parametrize(
    "source",
    [
        "y = missing + 1\n",
        "y = x\nx = 1\n",
        "del q\n",
        "def f():\n    return nowhere\n",
        "total += 1\n",
        "from os import *\n",
    ],
)
def test_refuse_before_any_text_runs(tmp_path, source):
    root, whole = _repo(tmp_path, "exit()\n" + source)

    @lr.lift(whole)
    def declare(loaded):
        return {}, lambda ns: None

    with pytest.raises(lr.LiftError) as error:
        lr.run_lift(root, declare)
    assert "exit" not in str(error.value)


def test_refuse_a_declared_name_nothing_reads(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    @lr.lift(whole)
    def declare(loaded):
        return {"spare": 1}, lambda ns: ns["y"]

    with pytest.raises(lr.LiftError, match="spare"):
        lr.run_lift(root, declare)


def test_supporting_text_runs_first_and_errors_name_the_legacy_line(tmp_path):
    source = "def double(v):\n    return v * 2\ny = double(n)\nz = 1 / 0\n"
    root, _ = _repo(tmp_path, source, [f"{A}:1-2", f"{A}:3-3", f"{A}:4-4"])

    @lr.lift(
        "_old_code_to_refactor/a.py:3-3",
        supporting=("_old_code_to_refactor/a.py:1-2",),
        inputs={"n": lr.BuiltInput(lambda: 4)},
    )
    def declare(loaded):
        return {"n": loaded["n"]}, lambda ns: ns["y"]

    assert lr.run_lift(root, declare).value == 8

    @lr.lift("_old_code_to_refactor/a.py:4-4")
    def broken(loaded):
        return {}, lambda ns: None

    with pytest.raises(ZeroDivisionError) as error:
        lr.run_lift(root, broken)
    frame = error.traceback[-1]
    assert str(frame.path).endswith(A) and frame.lineno + 1 == 4


def test_exit_call_is_a_lift_error(tmp_path):
    root, whole = _repo(tmp_path, "raise SystemExit(3)\n")

    @lr.lift(whole)
    def declare(loaded):
        return {}, lambda ns: None

    with pytest.raises(lr.LiftError, match="exit"):
        lr.run_lift(root, declare)


def test_adapted_copy_needs_a_current_diff(tmp_path):
    root, whole = _repo(tmp_path, "from os import *\ny = sep\n")
    folder = root / es.STORE / A
    (folder / "1-2.adapted.txt").write_text("from os import sep\ny = sep\n")
    (folder / "1-2.diff").write_text("stale")

    @lr.lift(whole, adapted=True)
    def declare(loaded):
        return {}, lambda ns: ns["y"]

    with pytest.raises(lr.LiftError, match="diff"):
        lr.run_lift(root, declare)
    (folder / "1-2.diff").write_text(
        lr.adapted_diff((folder / "1-2.txt").read_text(), (folder / "1-2.adapted.txt").read_text())
    )
    assert lr.run_lift(root, declare).value == os.sep


def test_digest_of_file_and_directory_inputs(tmp_path):
    root = make_repo(tmp_path, {"data/a": "1", "data/sub/b": "2"})

    def current():
        return {"d": lr.DiskInput("data", lr.digest_path(root / "data"), lambda p: p.name)}

    inputs = current()
    assert lr.load_inputs(root, inputs) == {"d": "data"}
    for change in ({"data/a": "3"}, {"data/c": "1"}):
        write(root, change)
        with pytest.raises(lr.InputChangedError, match="input changed"):
            lr.load_inputs(root, inputs)
        inputs = current()
    (root / "data/a").rename(root / "data/z")
    with pytest.raises(lr.InputChangedError):
        lr.load_inputs(root, inputs)


def test_digest_ignores_layout_and_docstrings_but_not_values():
    def one(x):
        return x + 1

    first = lr.declaration_digest(one)

    def one(x):
        """Said differently."""
        return (x + 1)  # fmt: skip

    assert lr.declaration_digest(one) == first

    def one(x):
        return x + 2

    assert lr.declaration_digest(one) != first


LIMIT = 3


def test_digest_refuses_a_name_its_module_defines():
    def uses(x):
        return LIMIT

    with pytest.raises(lr.LiftError, match="LIMIT"):
        lr.declaration_digest(uses)


@pytest.mark.parametrize(
    "source",
    [
        "tmp = 1\nclass C:\n    x = tmp\ndel tmp\n",
        "def f():\n    class C:\n        x = 1\n        y = x\n    return C\n",
        "tmp = 1\ntry:\n    print(tmp)\nfinally:\n    del tmp\n",
        "a = 2\nz = [a * i for i in range(3)]\n",
        "def f(x: Kind):\n    return x\nKind\n",
        "tmp = 1\ntry:\n    pass\nfinally:\n    print(tmp)\n    del tmp\n",
        "tmp = 1\ntry:\n    pass\nfinally:\n    print(tmp)\ndel tmp\n",
        "import os\ntry:\n    import sys\nexcept ImportError:\n    os.getcwd()\ndel os\n",
        "w = 2\ntotal = sum(w * v for v in range(3))\ndel w\n",
        "def f():\n    return g()\ndef g():\n    return 1\n",
    ],
)
def test_ordinary_legacy_forms_are_accepted(source):
    declared = {"Kind"} if "Kind" in source else set()
    lr.check_names([("a.py", ast.parse(source))], declared)


@pytest.mark.parametrize("source", ["class C:\n    x = y\ny = 1\n", "z = [a * i for i in range(3)]\na = 2\n"])
def test_a_name_read_before_it_is_set_is_refused_on_every_version(source):
    with pytest.raises(lr.LiftError):
        lr.check_names([("a.py", ast.parse(source))], set())


def finish(ns):
    return ns


def test_a_nested_definition_is_not_a_module_name():
    def declare(loaded):
        def finish(ns):
            return ns

        return {}, finish

    assert lr.declaration_digest(declare)
