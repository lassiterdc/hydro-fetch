"""What a test run says about itself: the code it tested, the tests it ranged over, its verdict.

Every run prints its record at the end. With ``--junitxml=PATH`` the same facts
are also properties of the report's test suite. Read the verdict there and not
the report's own counts, which show no failure for an interrupted run.

With ``-n`` (pytest-xdist) the workers collect and run the tests, and the process
that started them alone writes the record.

Only Python and pytest are needed here; pytest-xdist is not.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path

import pytest
from _pytest.junitxml import LogXML, xml_key

CHECKOUT = Path(__file__).resolve().parents[1]
PACKAGE_FILE = CHECKOUT / "src" / "hydro_fetch" / "__init__.py"
VOID_STATUS = 7  # pytest itself uses 0 to 6


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--purpose", default="not stated", help="the claim this run is to support, for its record")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Give the run a temporary folder of its own, before pytest settles on one.

    pytest empties the folder named by ``--basetemp`` when a run starts, and with
    it the files of another run using it. So the run gets a new folder inside.
    """
    if hasattr(config, "workerinput"):
        # An xdist worker: xdist put its folder inside the one of the process that started it.
        config.pluginmanager.register(WorkerCollection(config), "run-record")
        return
    parent = config.option.basetemp
    if parent is not None:
        os.makedirs(parent, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="hydro-fetch-tests-", dir=parent))
    config.option.basetemp = folder / "run"
    config.pluginmanager.register(RunRecord(config, folder), "run-record")


def load_package() -> tuple[str, int]:
    """Where ``hydro_fetch`` was loaded from, and the status to stop with unless that is this checkout (else 0)."""
    try:
        loaded = importlib.import_module("hydro_fetch").__file__
    except Exception as error:
        return f"could not be loaded: {type(error).__name__}: {error}", 1
    if loaded is None or Path(loaded).resolve() != PACKAGE_FILE:
        return str(loaded), VOID_STATUS
    return str(loaded), 0


def stop_message(tested_code: str, status: int) -> str:
    if status == VOID_STATUS:
        return f"VOID: hydro_fetch was loaded from {tested_code}, not {PACKAGE_FILE}"
    return f"hydro_fetch {tested_code}"


class Collection:
    """What collecting found. A serial run collects itself; under xdist every worker does."""

    def __init__(self, config: pytest.Config) -> None:
        self.config = config
        self.tests: list[str] = []
        self.left_out: dict[str, str] = {}
        self.unreadable: dict[str, str] = {}
        self.skipped: dict[str, str] = {}

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> Iterator[None]:
        self.tests = [item.nodeid for item in items]
        return (yield)

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.left_out.update((item.nodeid, "left out by a selection") for item in items)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.unreadable[report.nodeid] = report.longreprtext
        elif report.skipped:
            self.skipped[report.nodeid] = skip_reason(report)


class WorkerCollection(Collection):
    """An xdist worker: it checks the code it loads and hands on what it collected."""

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection(self) -> Iterator[None]:
        tested_code, status = load_package()
        if status:
            self.config.workeroutput["package"] = (tested_code, status)
            pytest.exit(stop_message(tested_code, status), returncode=status)
        return (yield)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_finish(self) -> None:
        """Write the facts to a file, before xdist says that this worker has collected.

        A file, because xdist passes on only one of two reports with the same text,
        no deselection, and nothing of a worker that dies.
        """
        facts = {name: getattr(self, name) for name in ("tests", "left_out", "unreadable", "skipped")}
        worker = self.config.workerinput
        Path(worker["record_folder"], f"{worker['workerid']}.json").write_text(json.dumps(facts), encoding="utf-8")


class RunRecord(Collection):
    """Collects the facts of one run, works out its verdict, and reports both."""

    def __init__(self, config: pytest.Config, folder: Path) -> None:
        super().__init__(config)
        self.folder = folder
        self.clock = time.monotonic()
        self.xml: LogXML | None = None
        self.collecting = False
        self.own_code = False
        self.void = False
        self.distributed = False
        self.internal_error = False
        self.lost_workers: dict[str, str] = {}
        self.interrupted_workers: set[object] = set()
        self.passed: set[str] = set()
        self.failed: dict[str, str] = {}
        self.expected_failures: dict[str, str] = {}
        self.printed: list[str] = []
        self.facts = {
            "purpose": config.option.purpose,
            "checkout": str(CHECKOUT),
            **git_state(),
            "paths": " ".join(config.args),
            "arguments": " ".join(config.invocation_params.args) or "none",
            "started": datetime.now().astimezone().isoformat(timespec="seconds"),
            "machine": f"{platform.node()} ({platform.platform()})",
            "python": platform.python_version(),
            "libraries": library_versions(),
        }

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionstart(self) -> None:
        """Delete an earlier report: a killed run writes none, and it must not stand in its place."""
        self.xml = self.config.stash.get(xml_key, None)
        if self.xml:
            Path(self.xml.logfile).unlink(missing_ok=True)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection(self) -> Iterator[None]:
        """Stop before any test unless ``hydro_fetch`` is the one of this checkout.

        Nothing before this may touch the search path. pytest writes no report
        for a run stopped before its collection, so the check is not earlier.
        A wrapper, because xdist ends the collection of the starting process.
        """
        self.collecting = True
        self.take_package(*load_package())
        return (yield)

    def take_package(self, tested_code: str, status: int) -> None:
        """Note where this process or a worker loaded ``hydro_fetch`` from, and stop if it may not be tested."""
        self.facts["tested_code"] = tested_code
        if not status:
            self.own_code = True
            return
        self.void = status == VOID_STATUS
        if self.void:
            self.facts["expected_code"] = str(PACKAGE_FILE)
        # Nothing is collected in a serial run that stops here, whatever other workers found.
        self.tests = []
        for found in (self.left_out, self.unreadable, self.skipped, self.failed, self.expected_failures, self.passed):
            found.clear()
        pytest.exit(stop_message(tested_code, status), returncode=status)

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node) -> None:
        self.distributed = True
        node.workerinput["record_folder"] = str(self.folder)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node) -> None:
        found = json.loads((self.folder / f"{node.gateway.id}.json").read_text(encoding="utf-8"))
        self.tests = found["tests"]
        self.left_out = found["left_out"]
        # In the order of the file; the reports xdist passed on add only what no worker's file has.
        self.unreadable = found["unreadable"] | self.unreadable
        self.skipped = found["skipped"] | self.skipped
        # A serial run then runs no test, and xdist would run those of the other files.
        if found["unreadable"] and not self.config.option.continue_on_collection_errors:
            pytest.exit(
                f"Interrupted: errors during collection: {len(found['unreadable'])}",
                returncode=pytest.ExitCode.INTERRUPTED,
            )

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error: object) -> None:
        package = getattr(node, "workeroutput", {}).get("package")
        if package:
            self.take_package(*package)
        elif error == "keyboard-interrupt":
            self.interrupted_workers.add(node)
        elif error:
            self.lost_workers[node.gateway.id] = str(error)

    def pytest_internalerror(self) -> None:
        self.internal_error = True  # of a worker too, which need not change the exit status

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "???":  # xdist's report on the test of a worker that went down
            # An interrupted test has no result in a serial run, so it is not reached.
            if report.node not in self.interrupted_workers:
                self.failed[report.nodeid] = "the worker running it crashed"
        elif report.failed:
            self.failed[report.nodeid] = f"failed in {report.when}"
        elif report.skipped and hasattr(report, "wasxfail"):
            self.expected_failures[report.nodeid] = report.wasxfail or "no reason given"
        elif report.skipped:
            self.skipped[report.nodeid] = skip_reason(report)
        elif report.when == "call":
            self.passed.add(report.nodeid)

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if not self.collecting or (self.config.option.collectonly and self.own_code):
            return  # no test was to be run, so there is nothing to give a verdict on
        reached = self.passed | self.failed.keys() | self.skipped.keys() | self.expected_failures.keys()
        not_reached = {
            test: "the run ended early" for test in self.tests if test not in reached and test not in self.left_out
        }
        if self.distributed:  # results arrive as the workers finish them
            position = {test: number for number, test in enumerate(self.tests)}
            self.failed = in_order(self.failed, position)
            self.expected_failures = in_order(self.expected_failures, position)
            self.skipped = in_order(self.skipped, position)
        broken = self.failed or self.unreadable or not_reached or self.lost_workers or self.internal_error
        if self.void:
            verdict = "VOID"
        elif exitstatus == 0 and self.tests and not broken:
            verdict = "pass"
        else:
            verdict = "fail"
            session.exitstatus = exitstatus or 1
        complete = bool(self.tests) and not (self.left_out or self.unreadable or not_reached)
        self.facts |= {
            "duration": f"{time.monotonic() - self.clock:.1f} s",
            "whole": "yes" if complete and ranges_over_all_tests(self.config) else "no",
            "verdict": verdict,
        }
        lists = {
            "unreadable_files": self.unreadable,
            "failed": self.failed,
            "expected_failures": self.expected_failures,
            "skipped": self.skipped,
            "left_out": self.left_out,
            "not_reached": not_reached,
        }
        if self.lost_workers:
            lists["lost_workers"] = self.lost_workers
        if self.xml:
            for name, value in self.facts.items():
                self.xml.add_global_property(name, value)
            self.xml.add_global_property("tests", "\n".join(self.tests))
            for name, entries in lists.items():
                self.xml.add_global_property(name, "\n".join(f"{test}: {why}" for test, why in entries.items()))
        self.printed = summary(self.facts, self.tests, lists)

    @pytest.hookimpl(trylast=True)
    def pytest_unconfigure(self) -> None:
        """Remove the temporary folder, then print; pytest has no summary step for a VOID run."""
        try:
            shutil.rmtree(self.folder)
        except OSError:
            if self.xml:
                Path(self.xml.logfile).unlink(missing_ok=True)
            raise  # files are left behind, so the run ends without a verdict
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        for line in self.printed:
            reporter.write_line(line) if reporter else print(line)


def git_state() -> dict[str, str]:
    """The commit of the checkout and the files that differ from it."""
    top, commit = git("rev-parse", "--show-toplevel"), git("rev-parse", "HEAD")
    if top is None or commit is None or Path(top).resolve() != CHECKOUT:
        return {"commit": "unknown: the checkout is not a git repository", "changed_files": "unknown"}
    return {"commit": commit, "changed_files": git("status", "--porcelain", "--untracked-files=all") or "none"}


def git(*args: str) -> str | None:
    # Inside a git hook GIT_DIR and its kin name a repository that may be another one.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    command = ["git", "--no-optional-locks", "-C", str(CHECKOUT), *args]
    try:
        return subprocess.run(command, env=env, capture_output=True, text=True, check=True).stdout.rstrip()
    except (OSError, subprocess.CalledProcessError):
        return None


def library_versions() -> str:
    """The installed versions of the libraries the package and its tests declare."""
    project = tomllib.loads((CHECKOUT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    versions = []
    for requirement in project["dependencies"] + project["optional-dependencies"]["test"]:
        name = re.split(r"[^\w.-]", requirement, maxsplit=1)[0]
        try:
            versions.append(f"{name} {importlib.metadata.version(name)}")
        except importlib.metadata.PackageNotFoundError:
            versions.append(f"{name} not installed")
    return ", ".join(versions)


def in_order(entries: dict[str, str], position: Mapping[str, int]) -> dict[str, str]:
    """The entries in the order of the tests; those of files, which are no tests, stay in front."""
    return dict(sorted(entries.items(), key=lambda entry: position.get(entry[0], -1)))


def ranges_over_all_tests(config: pytest.Config) -> bool:
    """Whether the run was pointed at ``tests`` and nothing kept a file from being collected."""
    options = config.option
    overrides = [entry for entry in options.override_ini or [] if not entry.startswith("addopts=")]
    return (
        {(config.invocation_params.dir / path).resolve() for path in config.args} == {CHECKOUT / "tests"}
        and config.inipath == CHECKOUT / "pyproject.toml"
        and not (options.ignore or options.ignore_glob or overrides or getattr(options, "lf", False))
    )


def skip_reason(report: pytest.CollectReport | pytest.TestReport) -> str:
    text = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
    return text.removeprefix("Skipped: ")


def summary(facts: Mapping[str, str], tests: list[str], lists: Mapping[str, Mapping[str, str]]) -> list[str]:
    """The printed record. A file whose tests all share an entry is named once, with their number."""
    sizes = Counter(test.partition("::")[0] for test in tests)
    lines = ["", "run record"]
    lines += [f"  {name.replace('_', ' ')}: {value}" for name, value in facts.items() if name != "verdict"]
    lines.append(f"  tests: {len(tests)}")
    lines += [f"    {path} ({size})" for path, size in sizes.items()]
    for name, entries in lists.items():
        if not entries:
            continue
        lines.append(f"  {name.replace('_', ' ')}: {len(entries)}")
        alike = Counter((test.partition("::")[0], why) for test, why in entries.items())
        for (path, why), count in alike.items():
            if count > 1 and count == sizes[path]:
                lines.append(f"    {path} (all {count}): {why}")
            else:
                lines += [
                    f"    {test}: {why}"
                    for test, reason in entries.items()
                    if (test.partition("::")[0], reason) == (path, why)
                ]
    lines.append(f"verdict: {facts['verdict']}")
    return lines
