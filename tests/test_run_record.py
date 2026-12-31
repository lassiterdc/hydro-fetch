"""The record of a run, checked on real pytest runs in a made-up checkout."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WHICH_FILE = "import hydro_fetch; print(hydro_fetch.__file__)"
PASSING = "def test_one(tmp_path): pass\ndef test_two(): pass\n"
SLOW = "import pathlib, time\ndef test_slow(tmp_path):\n    pathlib.Path('reached').touch()\n    time.sleep(60)\ndef test_after(): pass\n"


class Checkout:
    """A small repository with this project's settings and record, and tests of its own."""

    def __init__(self, folder: Path) -> None:
        self.root = folder / "checkout"
        self.report = folder / "report.xml"
        self.temporary = folder / "temporary"
        self.temporary.mkdir()
        package = self.root / "src" / "hydro_fetch"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (self.root / "tests").mkdir()
        (self.root / "tests" / "__init__.py").touch()
        (self.root / ".gitignore").write_text("__pycache__/\n")
        shutil.copy(ROOT / "pyproject.toml", self.root)
        shutil.copy(ROOT / "tests" / "conftest.py", self.root / "tests")

    def git(self, *args: str) -> str:
        identity = ["-c", "user.name=a", "-c", "user.email=a@example.org"]
        command = ["git", *identity, *args]
        return subprocess.run(command, cwd=self.root, capture_output=True, text=True, check=True).stdout.strip()

    def write(self, **files: str) -> None:
        for name, text in files.items():
            path = self.root / "tests" / f"{name}.py"
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)

    def start(self, *args: str, source: Path | None = None) -> subprocess.Popen[str]:
        env = {key: value for key, value in os.environ.items() if key != "PYTEST_ADDOPTS"}
        env |= {"PYTHONPATH": str(source or self.root / "src"), "TMPDIR": str(self.temporary)}
        command = [sys.executable, "-m", "pytest", f"--junitxml={self.report}", *args]
        return subprocess.Popen(
            command, cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )

    def run(self, *args: str, source: Path | None = None) -> tuple[int, str, dict[str, str]]:
        process = self.start(*args, source=source)
        output, _ = process.communicate(timeout=60)
        return process.returncode, output, self.record()

    def record(self) -> dict[str, str]:
        return {p.get("name", ""): p.get("value", "") for p in ElementTree.parse(self.report).iter("property")}

    def wait_until_reached(self) -> None:
        deadline = time.monotonic() + 30
        while not (self.root / "reached").exists():
            assert time.monotonic() < deadline
            time.sleep(0.05)


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


CASES = {
    "whole": ({"test_a": PASSING}, [], 0, "pass", "yes", {}),
    "one file": ({"test_a": PASSING, "test_b": PASSING}, ["tests/test_a.py"], 0, "pass", "no", {}),
    "selection": (
        {"test_a": PASSING},
        ["-k", "one"],
        0,
        "pass",
        "no",
        {"left_out": "tests/test_a.py::test_two: left out by a selection"},
    ),
    "ignored file": ({"test_a": PASSING, "test_b": PASSING}, ["--ignore=tests/test_b.py"], 0, "pass", "no", {}),
    "skipped": (
        {"test_a": "import pytest\n@pytest.mark.skip(reason='no key')\ndef test_one(): pass\n"},
        [],
        0,
        "pass",
        "yes",
        {"skipped": "tests/test_a.py::test_one: no key"},
    ),
    "expected failure": (
        {"test_a": "import pytest\n@pytest.mark.xfail(reason='not built')\ndef test_one(): assert False\n"},
        [],
        0,
        "pass",
        "yes",
        {"expected_failures": "tests/test_a.py::test_one: not built"},
    ),
    "failed": (
        {"test_a": "def test_one(tmp_path): assert False\n"},
        [],
        1,
        "fail",
        "yes",
        {"failed": "tests/test_a.py::test_one: failed in call"},
    ),
    "stopped at the first failure": (
        {"test_a": "def test_one(): assert False\ndef test_two(): pass\n"},
        ["-x"],
        1,
        "fail",
        "no",
        {
            "failed": "tests/test_a.py::test_one: failed in call",
            "not_reached": "tests/test_a.py::test_two: the run ended early",
        },
    ),
    "nothing collected": ({}, [], 5, "fail", "no", {}),
}


@pytest.mark.parametrize("case", CASES)
def test_verdict_whole_mark_and_lists(checkout: Checkout, case: str) -> None:
    files, args, expected_status, verdict, whole, lists = CASES[case]
    checkout.write(**files)
    status, output, record = checkout.run(*args)
    assert (status, record["verdict"], record["whole"]) == (expected_status, verdict, whole)
    assert output.rstrip().endswith(f"verdict: {verdict}")
    assert f"  whole: {whole}\n" in output
    names = ("failed", "expected_failures", "skipped", "left_out", "not_reached", "unreadable_files")
    assert {name: record[name] for name in names if record[name]} == lists
    for entry in lists.values():
        assert entry in output
    assert not list(checkout.temporary.iterdir())
    assert not (checkout.root / ".pytest_cache").exists()


def test_an_unreadable_file_is_named_and_the_others_are_listed(checkout: Checkout) -> None:
    checkout.write(test_a=PASSING, test_b="import no_such_module\n")
    status, output, record = checkout.run()
    assert (status, record["verdict"], record["whole"]) == (2, "fail", "no")
    assert record["tests"].splitlines() == ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]
    assert len(record["not_reached"].splitlines()) == 2
    assert record["unreadable_files"].startswith("tests/test_b.py: ")
    assert "No module named 'no_such_module'" in record["unreadable_files"]
    assert "No module named 'no_such_module'" in output.partition("run record")[2]


def test_an_interrupted_run_is_a_fail(checkout: Checkout) -> None:
    # Raised in the test and not sent as a signal: a suite started in the background ignores SIGINT.
    checkout.write(test_a=PASSING, test_b="def test_stops(): raise KeyboardInterrupt\ndef test_after(): pass\n")
    status, output, record = checkout.run()
    assert status == 2
    assert output.rstrip().endswith("verdict: fail")
    assert (record["verdict"], record["whole"]) == ("fail", "no")
    assert record["not_reached"].splitlines() == [
        "tests/test_b.py::test_stops: the run ended early",
        "tests/test_b.py::test_after: the run ended early",
    ]


def test_a_killed_run_leaves_no_record_and_no_earlier_one(checkout: Checkout) -> None:
    checkout.write(test_b=SLOW)
    checkout.report.write_text("an earlier report")
    process = checkout.start()
    checkout.wait_until_reached()
    process.kill()
    output, _ = process.communicate(timeout=30)
    assert "verdict" not in output
    assert not checkout.report.exists()


def test_another_copy_of_the_package_makes_the_run_void(checkout: Checkout, tmp_path: Path) -> None:
    other = tmp_path / "other"
    shutil.copytree(checkout.root / "src", other)
    checkout.write(test_a="import pathlib\npathlib.Path('reached').touch()\n" + PASSING)
    status, output, record = checkout.run(source=other)
    assert (status, record["verdict"], record["whole"], record["tests"]) == (7, "VOID", "no", "")
    assert record["tested_code"] == str(other / "hydro_fetch" / "__init__.py")
    assert record["expected_code"] == str(checkout.root / "src" / "hydro_fetch" / "__init__.py")
    assert output.rstrip().endswith("verdict: VOID")
    assert not (checkout.root / "reached").exists()


def test_a_copy_inside_the_checkout_is_another_copy(checkout: Checkout) -> None:
    inner = checkout.root / "inner" / "src"
    shutil.copytree(checkout.root / "src", inner)
    checkout.write(test_a=PASSING)
    assert checkout.run(source=inner)[2]["verdict"] == "VOID"


def test_a_package_that_cannot_be_loaded_is_a_fail_and_not_void(checkout: Checkout) -> None:
    (checkout.root / "src" / "hydro_fetch" / "__init__.py").write_text("import no_such_module\n")
    checkout.write(test_a=PASSING)
    status, _, record = checkout.run()
    assert (status, record["verdict"], record["tests"]) == (1, "fail", "")
    assert record["tested_code"].startswith("could not be loaded: ModuleNotFoundError")


def test_facts_of_a_clean_and_of_a_changed_checkout(checkout: Checkout) -> None:
    checkout.write(test_a=PASSING)
    assert checkout.run()[2]["commit"].startswith("unknown")
    checkout.git("init", "--quiet")
    checkout.git("add", ".")
    checkout.git("commit", "--quiet", "--message=a")
    _, output, record = checkout.run()
    assert record["checkout"] == str(checkout.root)
    assert record["commit"] == checkout.git("rev-parse", "HEAD")
    assert (record["changed_files"], record["purpose"], record["paths"]) == ("none", "not stated", "tests")
    assert record["python"] == ".".join(map(str, sys.version_info[:3]))
    assert f"pytest {pytest.__version__}" in record["libraries"]
    assert record["started"] and record["duration"] and record["machine"]
    for name in ("checkout", "commit", "started", "duration", "machine", "python", "libraries"):
        assert f"  {name}: {record[name]}\n" in output
    checkout.write(test_a=PASSING + "\n", test_new=PASSING)
    changed = checkout.run("--purpose", "a trial")[2]
    assert changed["changed_files"].splitlines() == [" M tests/test_a.py", "?? tests/test_new.py"]
    assert changed["purpose"] == "a trial"


@pytest.mark.parametrize("shared", [False, True])
def test_a_run_that_ends_leaves_the_folder_of_a_running_one(checkout: Checkout, shared: bool) -> None:
    base = [f"--basetemp={checkout.temporary / 'shared'}"] if shared else []
    waits = "import pathlib, time\ndef test_w(tmp_path):\n    pathlib.Path('reached').touch()\n    while pathlib.Path('reached').exists(): time.sleep(0.05)\n    assert tmp_path.exists()\n"
    checkout.write(test_a="def test_one(tmp_path): assert False\n", test_b=waits)
    process = checkout.start("tests/test_b.py", *base)
    checkout.wait_until_reached()
    checkout.report = checkout.report.with_name("second.xml")
    assert checkout.run("tests/test_a.py", *base)[0] == 1
    (checkout.root / "reached").unlink()
    output, _ = process.communicate(timeout=30)
    assert process.returncode == 0, output
    assert not list(checkout.temporary.rglob("hydro-fetch-tests-*"))


def test_collecting_alone_gives_no_verdict(checkout: Checkout) -> None:
    checkout.write(test_a=PASSING)
    status, output, record = checkout.run("--collect-only")
    assert (status, record) == (0, {})
    assert "verdict" not in output


def test_collecting_alone_on_another_copy_is_void(checkout: Checkout, tmp_path: Path) -> None:
    other = tmp_path / "other"
    shutil.copytree(checkout.root / "src", other)
    checkout.write(test_a=PASSING)
    status, output, record = checkout.run("--collect-only", source=other)
    assert (status, record["verdict"]) == (7, "VOID")
    assert record["tested_code"] == str(other / "hydro_fetch" / "__init__.py")
    assert record["expected_code"] == str(checkout.root / "src" / "hydro_fetch" / "__init__.py")
    assert output.rstrip().endswith("verdict: VOID")


def test_files_written_while_collecting_are_removed(checkout: Checkout) -> None:
    hook = "def pytest_collection_modifyitems(config): (config._tmp_path_factory.getbasetemp() / 'x').touch()\n"
    checkout.write(test_a="import no_such_module\n")
    folder = checkout.root / "tests" / "inner"
    folder.mkdir()
    (folder / "conftest.py").write_text(hook)
    (folder / "test_b.py").write_text(PASSING)
    assert checkout.run()[0] == 2
    assert not list(checkout.temporary.iterdir())


def test_this_run_and_a_new_process_load_this_checkout(tmp_path: Path) -> None:
    import hydro_fetch

    expected = ROOT / "src" / "hydro_fetch" / "__init__.py"
    assert Path(hydro_fetch.__file__).resolve() == expected
    done = subprocess.run([sys.executable, "-c", WHICH_FILE], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert Path(done.stdout.strip()).resolve() == expected


def test_this_checkout_is_void_with_a_second_copy_on_the_path(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "src" / "hydro_fetch", tmp_path / "hydro_fetch")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    done = subprocess.run([sys.executable, "-m", "pytest"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert done.returncode == 7, done.stdout
    assert done.stdout.rstrip().endswith("verdict: VOID")


# What differs between any two runs, and the arguments, which name the processes.
OWN_TO_A_RUN = {"started", "duration", "arguments"}
SKIPPING = """
import pytest
@pytest.mark.skip(reason='no key')
def test_marked(): pass
def test_inside(): pytest.skip('no data')
@pytest.mark.xfail(reason='not built')
def test_expected(): assert False
"""
NEEDS = "import pytest\ndef needs(): pytest.importorskip('no_such_module')\n"
SKIPPED_FILE = "from tests.helper import needs\nneeds()\n"
PARALLEL = {
    "pass": ({"test_a": PASSING, "test_b": PASSING}, []),
    "selection": ({"test_a": PASSING}, ["-k", "one"]),
    "failure": (
        {
            "test_a": "import time\ndef test_slow(): time.sleep(0.5); assert False\ndef test_two(): pass\n",
            "test_b": "def test_quick(): assert False\n",
        },
        [],
    ),
    "skips": ({"test_a": SKIPPING, "test_b": PASSING}, []),
    # xdist passes on one of two reports with the same text.
    "files skipped alike": ({"helper": NEEDS, "test_a": SKIPPED_FILE, "test_b": SKIPPED_FILE, "test_c": PASSING}, []),
    "unreadable file": ({"test_a": PASSING, "test_b": "import no_such_module\n"}, []),
    "nothing collected": ({}, []),
}


def both(checkout: Checkout, *args: str, source: Path | None = None) -> list[tuple[int, dict[str, str]]]:
    """A serial run and one in two processes: their status and their record."""
    runs = []
    for processes in ([], ["-n", "2"]):
        status, output, record = checkout.run(*processes, *args, source=source)
        assert output.rstrip().endswith(f"verdict: {record['verdict']}"), output
        assert output.count("run record") == 1
        assert not list(checkout.temporary.iterdir())
        runs.append((status, {name: value for name, value in record.items() if name not in OWN_TO_A_RUN}))
    return runs


@pytest.mark.parametrize("case", PARALLEL)
def test_two_processes_give_the_record_of_a_serial_run(checkout: Checkout, case: str) -> None:
    files, args = PARALLEL[case]
    checkout.write(**files)
    serial, parallel = both(checkout, *args)
    assert parallel == serial


def test_two_processes_on_another_copy_are_void_as_a_serial_run_is(checkout: Checkout, tmp_path: Path) -> None:
    other = tmp_path / "other"
    shutil.copytree(checkout.root / "src", other)
    checkout.write(test_a=PASSING)
    serial, parallel = both(checkout, source=other)
    assert parallel == serial
    assert (parallel[0], parallel[1]["verdict"]) == (7, "VOID")


def test_another_copy_in_a_worker_alone_makes_the_run_void(checkout: Checkout, tmp_path: Path) -> None:
    other = tmp_path / "other"
    shutil.copytree(checkout.root / "src", other)
    checkout.write(test_a="import pathlib\ndef test_one(): pathlib.Path('reached').touch()\n")
    (checkout.root / "conftest.py").write_text(
        f"import os, sys\nif os.environ.get('PYTEST_XDIST_WORKER') == 'gw1': sys.path.insert(0, {str(other)!r})\n"
    )
    status, output, record = checkout.run("-n", "2")
    assert (status, record["verdict"], record["whole"], record["tests"]) == (7, "VOID", "no", ""), output
    assert record["tested_code"] == str(other / "hydro_fetch" / "__init__.py")
    assert record["expected_code"] == str(checkout.root / "src" / "hydro_fetch" / "__init__.py")
    assert not (checkout.root / "reached").exists()
    assert not list(checkout.temporary.iterdir())


def test_a_crashed_worker_is_a_fail_that_names_the_test(checkout: Checkout) -> None:
    checkout.write(test_a="import os\ndef test_dies(): os._exit(1)\n", test_b=PASSING)
    status, output, record = checkout.run("-n", "2")
    assert (status, record["verdict"]) == (1, "fail"), output
    assert record["failed"] == "tests/test_a.py::test_dies: the worker running it crashed"
    assert record["lost_workers"]
    assert not record["not_reached"]
    assert not list(checkout.temporary.iterdir())


def test_an_interrupt_in_a_worker_does_not_count_as_a_failure(checkout: Checkout) -> None:
    checkout.write(test_a="def test_stops(): raise KeyboardInterrupt\n")
    status, output, record = checkout.run("-n", "2")
    assert (status, record["verdict"], record["failed"]) == (2, "fail", ""), output
    assert record["not_reached"] == "tests/test_a.py::test_stops: the run ended early"
