from __future__ import annotations

import ast
import os
import sys
import time
import types

import numpy as np
import pytest

from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr

from ._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"
FIELDS = ("texts", "prepare", "picker", "case", "environment")


def pick_y(namespace):
    return {"y": namespace["y"]}


def pick_y_via_local(namespace):
    value = namespace["y"]
    return {"y": value}


def pick_y_plain(namespace):
    return {"y": namespace["y"] + 0}


def _repo(tmp_path, source, names=None):
    whole = f"{A}:1-{len(source.splitlines())}"
    root = make_repo(tmp_path, {A: source})
    es.write(root, names or [whole])
    return root, whole


def _declare(item, names=None, stand_ins=None, cases=None, adapted=False):
    @lr.lift(item, cases=cases, adapted=adapted)
    def prepare(loaded):
        return names or {}, stand_ins or {}

    return prepare


def _changed(first, second):
    return [name for name in FIELDS if getattr(first, name) != getattr(second, name)]


def _prepare_n(loaded):
    return {"n": loaded["n"]}, {}


def _build_n(values, folder):
    return {"n": values["n"]}


def _with_adapted(tmp_path, adapted_text, source="y = 1\n"):
    root, whole = _repo(tmp_path, source)
    folder = root / es.STORE / A
    (folder / "1-1.adapted.txt").write_text(adapted_text)
    (folder / "1-1.diff").write_text(lr.adapted_diff((folder / "1-1.txt").read_text(), adapted_text))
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

    with pytest.raises(lr.LiftError) as error:
        lr.run_lift(root, _declare(whole), pick_y)
    assert "exit" not in str(error.value)


def test_refuse_a_declared_name_nothing_reads(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    with pytest.raises(lr.LiftError, match="spare"):
        lr.run_lift(root, _declare(whole, names={"spare": 1}), pick_y)


def test_supporting_text_runs_first_and_errors_name_the_legacy_line(tmp_path):
    source = "def double(v):\n    return v * 2\ny = double(n)\nz = 1 / 0\n"
    root, _ = _repo(tmp_path, source, [f"{A}:1-2", f"{A}:3-3", f"{A}:4-4"])

    def values():
        return {"n": 4}

    def build(values, folder):
        return {"n": values["n"]}

    @lr.lift(
        f"{A}:3-3",
        supporting=(f"{A}:1-2",),
        cases={"only": lr.Case(values=values, build=build)},
    )
    def prepare(loaded):
        return {"n": loaded["n"]}, {}

    assert lr.run_lift(root, prepare, pick_y, case="only").outputs == {"y": 8}

    @lr.lift(f"{A}:4-4")
    def broken(loaded):
        return {}, {}

    with pytest.raises(ZeroDivisionError) as error:
        lr.run_lift(root, broken, pick_y)
    frame = error.traceback[-1]
    assert str(frame.path).endswith(A) and frame.lineno + 1 == 4


def test_exit_call_is_a_lift_error(tmp_path):
    root, whole = _repo(tmp_path, "raise SystemExit(3)\n")

    with pytest.raises(lr.LiftError, match="exit"):
        lr.run_lift(root, _declare(whole), pick_y)


def test_adapted_copy_needs_a_current_diff(tmp_path):
    root, whole = _repo(tmp_path, "from os import *\ny = sep\n")
    folder = root / es.STORE / A
    (folder / "1-2.adapted.txt").write_text("from os import sep\ny = sep\n")
    (folder / "1-2.diff").write_text("stale")

    @lr.lift(whole, adapted=True)
    def declare(loaded):
        return {}, {}

    with pytest.raises(lr.LiftError, match="diff"):
        lr.run_lift(root, declare, pick_y)
    (folder / "1-2.diff").write_text(
        lr.adapted_diff((folder / "1-2.txt").read_text(), (folder / "1-2.adapted.txt").read_text())
    )
    assert lr.run_lift(root, declare, pick_y).outputs == {"y": os.sep}


def test_old_run_takes_the_unedited_text(tmp_path):
    root, whole = _with_adapted(tmp_path, "y = 2\n")

    @lr.lift(whole, adapted=True)
    def declare(loaded):
        return {}, {}

    live = lr.run_lift(root, declare, pick_y)
    old = lr.run_lift(root, declare, pick_y, unedited=True)
    assert live.outputs == {"y": 2}
    assert old.outputs == {"y": 1}
    assert live.digests.texts != old.digests.texts


def test_five_digests_each_change_alone(tmp_path):
    root, whole = _repo(tmp_path / "base", "y = 1\n")
    other_root, _ = _repo(tmp_path / "text", "y = 2\n")

    @lr.lift(whole)
    def prepare_one(loaded):
        return {}, {}

    @lr.lift(whole)
    def prepare_two(loaded):
        names = {}
        return names, {}

    base = lr.run_lift(root, prepare_one, pick_y).digests
    assert isinstance(base, lr.Digests)
    assert all(getattr(base, name) for name in FIELDS)
    assert base.environment == lr.environment_digest()

    assert _changed(base, lr.run_lift(other_root, prepare_one, pick_y).digests) == ["texts"]
    assert _changed(base, lr.run_lift(root, prepare_two, pick_y).digests) == ["prepare"]
    assert _changed(base, lr.run_lift(root, prepare_one, pick_y_plain).digests) == ["picker"]
    assert _changed(base, lr.run_lift(root, prepare_one, pick_y, environment="first").digests) == ["environment"]

    first_root, _ = _with_adapted(tmp_path / "adapt-one", "y = 2\n")
    second_root, _ = _with_adapted(tmp_path / "adapt-two", "y = 3\n")

    @lr.lift(whole, adapted=True)
    def adapted(loaded):
        return {}, {}

    adapted_first = lr.run_lift(first_root, adapted, pick_y).digests
    adapted_second = lr.run_lift(second_root, adapted, pick_y).digests
    assert _changed(adapted_first, adapted_second) == ["texts"]

    values_root, values_whole = _repo(tmp_path / "values", "y = n\n")

    def values_one():
        return {"n": 1}

    def values_two():
        return {"n": 2}

    def build_one(values, folder):
        return {"n": values["n"]}

    def build_two(values, folder):
        built = {"n": values["n"]}
        return built

    one_case = lr.run_lift(
        values_root,
        lr.lift(values_whole, cases={"only": lr.Case(values=values_one, build=build_one)})(_prepare_n),
        pick_y,
        case="only",
    ).digests
    two_values = lr.run_lift(
        values_root,
        lr.lift(values_whole, cases={"only": lr.Case(values=values_two, build=build_one)})(_prepare_n),
        pick_y,
        case="only",
    ).digests
    two_build = lr.run_lift(
        values_root,
        lr.lift(values_whole, cases={"only": lr.Case(values=values_one, build=build_two)})(_prepare_n),
        pick_y,
        case="only",
    ).digests
    assert _changed(one_case, two_values) == ["case"]
    assert _changed(one_case, two_build) == ["case"]


def test_plain_values_may_be_arrays_numbers_and_text(tmp_path):
    root, whole = _repo(tmp_path / "arrays", "y = n\n")
    array = np.array([1.0, 2.0])

    def values():
        return {"n": array}

    def build(values, folder):
        return {"n": values["n"]}

    @lr.lift(whole, cases={"only": lr.Case(values=values, build=build)})
    def prepare(loaded):
        return {"n": loaded["n"]}, {}

    side = lr.run_lift(root, prepare, pick_y, case="only")
    assert np.array_equal(side.outputs["y"], array)


def test_case_values_must_be_plain(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    def values():
        return {"bad": object()}

    def build(values, folder):
        return {}

    @lr.lift(whole, cases={"only": lr.Case(values=values, build=build)})
    def prepare(loaded):
        return {}, {}

    with pytest.raises(lr.LiftError, match="plain"):
        lr.run_lift(root, prepare, pick_y, case="only")


def test_each_side_gets_a_fresh_build(tmp_path):
    root, whole = _repo(tmp_path, "y = n\n")
    builds = []

    def values():
        return {"n": [1]}

    def build(values, folder):
        built = {"n": list(values["n"])}
        builds.append(built)
        return built

    @lr.lift(whole, cases={"only": lr.Case(values=values, build=build)})
    def prepare(loaded):
        return {"n": loaded["n"]}, {}

    side = lr.run_lift(root, prepare, pick_y, case="only")
    assert side.outputs == {"y": [1]}
    assert len(builds) == 1
    one = side.build(tmp_path)
    two = side.build(tmp_path)
    assert one is not two and one["n"] is not two["n"]
    one["n"].append(2)
    assert two["n"] == [1]


def test_named_cases_are_chosen_by_name(tmp_path):
    root, whole = _repo(tmp_path, "y = n\n")

    def values_one():
        return {"n": 1}

    def values_two():
        return {"n": 2}

    def build(values, folder):
        return {"n": values["n"]}

    @lr.lift(
        whole,
        cases={"one": lr.Case(values=values_one, build=build), "two": lr.Case(values=values_two, build=build)},
    )
    def prepare(loaded):
        return {"n": loaded["n"]}, {}

    assert lr.run_lift(root, prepare, pick_y, case="one").outputs == {"y": 1}
    assert lr.run_lift(root, prepare, pick_y, case="two").outputs == {"y": 2}
    with pytest.raises(lr.LiftError, match="which case"):
        lr.run_lift(root, prepare, pick_y)
    with pytest.raises(lr.LiftError, match="unknown case"):
        lr.run_lift(root, prepare, pick_y, case="three")


def test_picker_must_return_named_outputs(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    def pick_value(namespace):
        return namespace["y"]

    with pytest.raises(lr.LiftError, match="mapping"):
        lr.run_lift(root, _declare(whole), pick_value)


def test_prepare_may_return_only_names(tmp_path):
    root, whole = _repo(tmp_path, "y = n\n")

    def prepare(loaded):
        return {"n": 4}

    side = lr.run_lift(root, lr.lift(whole)(prepare), pick_y)
    assert side.outputs == {"y": 4}


def test_stand_in_is_active_only_while_the_legacy_text_runs(tmp_path):
    root, whole = _repo(tmp_path, "y = time.time()\n")
    original = time.time

    @lr.lift(whole)
    def prepare(loaded):
        return {"time": time}, {"time.time": lambda: 42.0}

    side = lr.run_lift(root, prepare, pick_y)
    assert side.outputs == {"y": 42.0}
    assert time.time is original


def test_a_dotted_stand_in_needs_its_module(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    @lr.lift(whole)
    def prepare(loaded):
        return {}, {"definitely_missing_module.attr": 1}

    with pytest.raises(lr.LiftError, match="adapted"):
        lr.run_lift(root, prepare, pick_y)


def test_a_stand_in_for_a_removed_library_needs_an_adapted_copy(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    @lr.lift(whole)
    def prepare(loaded):
        return {}, {"definitely_missing_module": types.SimpleNamespace()}

    with pytest.raises(lr.LiftError, match="adapted"):
        lr.run_lift(root, prepare, pick_y)


def test_star_import_is_allowed_only_with_a_module_stand_in(tmp_path):
    root, whole = _repo(tmp_path, "from fake_helpers import *\ny = value + 1\n")

    with pytest.raises(lr.LiftError, match="stand-in"):
        lr.run_lift(root, _declare(whole), pick_y)

    @lr.lift(whole)
    def prepare(loaded):
        return {}, {"fake_helpers": types.SimpleNamespace(value=2, __all__=("value",))}

    side = lr.run_lift(root, prepare, pick_y)
    assert side.outputs == {"y": 3}
    assert "fake_helpers" not in sys.modules


def test_star_import_from_a_dotted_module_uses_a_module_stand_in(tmp_path):
    root, whole = _repo(tmp_path, "from fake_pkg.mod import *\ny = value + 1\n")

    @lr.lift(whole)
    def prepare(loaded):
        return {}, {"fake_pkg.mod": types.SimpleNamespace(value=2, __all__=("value",))}

    side = lr.run_lift(root, prepare, pick_y)
    assert side.outputs == {"y": 3}
    assert "fake_pkg.mod" not in sys.modules


def test_run_script_runs_bash_in_a_temporary_folder(tmp_path):
    root = make_repo(
        tmp_path,
        {
            f"{LEGACY}/s/run.sh": 'source lib.sh\ncp lib.txt out.txt\necho "$WHO"\n',
            f"{LEGACY}/s/lib.sh": "echo sourced > lib.txt\n",
        },
    )
    main = f"{LEGACY}/s/run.sh:1-3"
    lib = f"{LEGACY}/s/lib.sh:1-1"
    es.write(root, [main, lib])

    def values():
        return {"who": "world"}

    def build(values, folder):
        (folder / "in.txt").write_text(values["who"])
        return {"who": values["who"]}

    @lr.lift(main, supporting=(lib,), cases={"day": lr.Case(values=values, build=build)})
    def prepare(loaded):
        return {"WHO": loaded["who"]}, {}

    def pick_script(state):
        folder = state["folder"]
        return {"out": (folder / "out.txt").read_text(), "stdout": state["stdout"].strip()}

    side = lr.run_script(root, prepare, pick_script, case="day")
    assert isinstance(side, lr.OldSide)
    assert side.outputs == {"out": "sourced\n", "stdout": "world"}
    assert all(getattr(side.digests, name) for name in FIELDS)


def test_run_script_fails_on_a_nonzero_exit(tmp_path):
    root = make_repo(tmp_path, {f"{LEGACY}/s/bad.sh": "exit 3\n"})
    key = f"{LEGACY}/s/bad.sh:1-1"
    es.write(root, [key])

    with pytest.raises(lr.LiftError, match="status 3"):
        lr.run_script(root, _declare(key), pick_y)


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


def test_digest_ignores_a_top_level_decorator(tmp_path):
    root, whole = _repo(tmp_path, "y = 1\n")

    def first():
        @lr.lift(whole)
        def same(loaded):
            return {}, {}

        return same

    def second():
        @lr.lift(whole, supporting=(f"{A}:1-1",))
        def same(loaded):
            return {}, {}

        return same

    one, two = first(), second()
    assert lr.declaration_digest(one.prepare) == lr.declaration_digest(two.prepare)
    assert lr.run_lift(root, one, pick_y).digests.prepare == lr.run_lift(root, two, pick_y).digests.prepare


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


def test_a_nested_definition_is_not_a_module_name():
    def declare(loaded):
        def finish(namespace):
            return namespace

        return {}, finish

    assert lr.declaration_digest(declare)
