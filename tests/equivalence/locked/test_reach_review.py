"""Reviewer's tests of the reach report."""

from __future__ import annotations

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import reach
from hydro_fetch.equivalence.lift_runner import adapted_diff

from .._support import LEGACY, write
from .test_reach import A, _choose_module, _reasons, _repo

S = f"{LEGACY}/s.py"
KEY_S = f"{S}:1-4"
HELPER = "def helper(x):\n    if x:\n        return 1\n    return 0\n"


def _module(root, items, supporting=()):
    """A corpus module with one declaration per (key, path, last line), all sharing one picker."""
    lines = [
        "from hydro_fetch.equivalence.capability_census import RejectedArms",
        "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
        "from hydro_fetch.equivalence.lift_runner import lift",
        "",
        "def _pick(namespace):",
        '    return {"out": 1}',
        "",
    ]
    for index, (item, file, end) in enumerate(items):
        lines += [
            f'@lift("{item}", supporting={tuple(supporting)!r})',
            f"def _prepare{index}(loaded):",
            "    return {}, {}",
            "",
            f"test_{index} = equivalence(",
            f'    Evidence(path="{file}", start_line=1, end_line={end}, segment_digest="digest",',
            '             extraction_method="lifted", operation_class="elementwise",',
            '             rejected_arms=RejectedArms("choosing"), reference_value=None, known_limits=()),',
            f"    declaration=_prepare{index},",
            '    new=lambda inputs: {"out": 1},',
            ")(_pick)",
            "",
        ]
    write(root, {"tests/equivalence/corpus/fitness.py": "\n".join(lines)})


def test_a_case_that_cannot_run_is_a_finding(tmp_path):
    # The report lists only shell scripts and child processes as not measured.
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True}, picker='return {"out": namespace["missing"]}')
    es.write(root)
    assert isinstance(reach.check(root, "fitness"), cr.Findings)


def test_a_line_run_in_a_thread_is_reached(tmp_path):
    # The legacy texts run dask's threaded scheduler.
    text = "import threading\ndef work():\n    return 1\nt = threading.Thread(target=work)\nt.start()\nt.join()\n"
    root = _repo(tmp_path, files={A: text})
    keys = [f"{A}:{first}-{last}" for first, last in cr.read_manifest(root)["files"][A]["items"]]
    _whole(root, keys)
    es.write(root)
    assert reach.report(root, "fitness").unreached == ()


def _whole(root, keys):
    """Declare the last item of a file, with every earlier item as a supporting step."""
    first, last = (int(part) for part in keys[-1].rsplit(":", 1)[1].split("-"))
    path = keys[-1].rsplit(":", 1)[0]
    lines = [
        "from hydro_fetch.equivalence.capability_census import RejectedArms",
        "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
        "from hydro_fetch.equivalence.lift_runner import lift",
        "",
        f'@lift("{keys[-1]}", supporting={tuple(keys[:-1])!r})',
        "def _prepare(loaded):",
        "    return {}, {}",
        "",
        "@equivalence(",
        f'    Evidence(path="{path}", start_line={first}, end_line={last}, segment_digest="digest",',
        '             extraction_method="lifted", operation_class="elementwise",',
        '             rejected_arms=RejectedArms("choosing"), reference_value=None, known_limits=()),',
        "    declaration=_prepare,",
        '    new=lambda inputs: {"out": 1},',
        ")",
        "def test_whole(namespace):",
        '    return {"out": 1}',
        "",
    ]
    write(root, {"tests/equivalence/corpus/fitness.py": "\n".join(lines)})


def test_a_child_process_is_listed_as_not_measured(tmp_path):
    text = (
        "import os\n"
        "def work():\n"
        "    return 1\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    work()\n"
        "    os._exit(0)\n"
        "status = os.waitpid(pid, 0)\n"
    )
    root = _repo(tmp_path, files={A: text})
    _whole(root, [f"{A}:{first}-{last}" for first, last in cr.read_manifest(root)["files"][A]["items"]])
    es.write(root)
    outcome = reach.report(root, "fitness")
    assert outcome.not_measured, outcome.unreached


def test_two_declarations_that_share_a_picker_are_both_run(tmp_path):
    second = f"{LEGACY}/c.py"
    root = _repo(tmp_path, files={A: "a = 1\n", second: "c = 1\n"})
    _module(root, [(f"{A}:1-1", A, 1), (f"{second}:1-1", second, 1)])
    es.write(root)
    assert reach.report(root, "fitness").unreached == ()


def test_reasons_accepted_for_each_system_are_accepted_for_all(tmp_path):
    root = _repo(tmp_path, files={A: "value = helper(True)\n", S: HELPER}, row_systems={S: "normalization"})
    _module(root, [(f"{A}:1-1", A, 1)], supporting=(KEY_S,))
    es.write(root)
    for system in ("fitness", "normalization"):
        unreached = reach.report(root, system).unreached
        _reasons(root, system, [(line.path, line.line, "no case") for line in unreached])
        assert reach.report(root, system).findings == ()
    assert reach.report(root).findings == ()


def test_unreached_lines_are_numbered_as_in_the_legacy_file(tmp_path):
    original = 'flag = True\nif flag:\n    answer = "yes"\nelse:\n    answer = "no"\n'
    adapted = "extra = 0\n" + original
    root = _repo(tmp_path, files={A: original})
    keys = [f"{A}:{first}-{last}" for first, last in cr.read_manifest(root)["files"][A]["items"]]
    _whole(root, keys)
    module = root / "tests/equivalence/corpus/fitness.py"
    module.write_text(module.read_text().replace("supporting=())", "supporting=(), adapted=True)"))
    es.write(root)
    item = cr.parse_key(keys[0])
    es.text_path(root, item, ".adapted.txt").write_text(adapted)
    es.text_path(root, item, ".diff").write_text(adapted_diff(original, adapted))
    outcome = reach.report(root, "fitness")
    assert outcome.unreached == (reach.Line(A, 5),), outcome


def test_an_unreached_line_of_a_text_that_starts_a_process_is_reported(tmp_path):
    # The report lists the child process apart; the parent's own lines are still measured.
    text = (
        "import subprocess\n"
        "flag = True\n"
        'subprocess.run(["true"], check=True)\n'
        "if flag:\n"
        '    answer = "yes"\n'
        "else:\n"
        '    answer = "no"\n'
    )
    root = _repo(tmp_path, files={A: text})
    _whole(root, [f"{A}:{first}-{last}" for first, last in cr.read_manifest(root)["files"][A]["items"]])
    es.write(root)
    assert reach.Line(A, 7) in reach.report(root, "fitness").unreached


def test_a_measured_step_stays_measured_when_a_shell_item_names_it(tmp_path):
    shell = f"{LEGACY}/run.sh"
    root = _repo(tmp_path, files={A: "value = helper(True)\n", S: HELPER, shell: "#!/bin/bash\necho hi\n"})
    _module(root, [(f"{A}:1-1", A, 1), (f"{shell}:1-2", shell, 2)], supporting=(KEY_S,))
    es.write(root)
    assert reach.Line(S, 4) in reach.report(root, "fitness").unreached


def test_a_longer_adapted_item_does_not_take_the_lines_of_the_next_item(tmp_path):
    original = "def helper():\n    return 1\nvalue = helper()\nother = value\n"
    adapted = "a = 0\nb = 0\ndef helper():\n    return 1\n"
    root = _repo(tmp_path, files={A: original})
    keys = [f"{A}:{first}-{last}" for first, last in cr.read_manifest(root)["files"][A]["items"]]
    assert keys == [f"{A}:1-2", f"{A}:3-4"]
    _whole(root, keys)
    module = root / "tests/equivalence/corpus/fitness.py"
    module.write_text(
        module.read_text().replace(f"supporting=('{keys[0]}',))", f"supporting=('{keys[0]}',), adapted=True)")
    )
    es.write(root)
    item = cr.parse_key(keys[0])
    stored = "".join(original.splitlines(True)[:2])
    es.text_path(root, item, ".adapted.txt").write_text(adapted)
    es.text_path(root, item, ".diff").write_text(adapted_diff(stored, adapted))
    outcome = reach.report(root, "fitness")
    assert outcome.findings == ()


def test_identical_texts_of_two_files_keep_their_own_lines(tmp_path):
    # Code objects compare equal without their file name; both texts run.
    other = f"{LEGACY}/c.py"
    root = _repo(tmp_path, files={A: "limit = 3\n", other: "limit = 3\n"})
    _module(root, [(f"{A}:1-1", A, 1)], supporting=(f"{other}:1-1",))
    es.write(root)
    assert reach.report(root, "fitness").unreached == ()
