"""What a test run says about itself: the code it tested, the tests it ranged over, its verdict.

Every run prints its record at the end. With ``--junitxml=PATH`` the same facts
are also properties of the report's test suite. Read the verdict there and not
the report's own counts, which show no failure for an interrupted run.

Only Python and pytest are needed here.
"""

from __future__ import annotations

import importlib
import importlib.metadata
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
    parent = config.option.basetemp
    if parent is not None:
        os.makedirs(parent, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="hydro-fetch-tests-", dir=parent))
    config.option.basetemp = folder / "run"
    config.pluginmanager.register(RunRecord(config, folder), "run-record")


class RunRecord:
    """Collects the facts of one run, works out its verdict, and reports both."""

    def __init__(self, config: pytest.Config, folder: Path) -> None:
        self.config = config
        self.folder = folder
        self.clock = time.monotonic()
        self.xml: LogXML | None = None
        self.collecting = False
        self.own_code = False
        self.void = False
        self.tests: list[str] = []
        self.passed: set[str] = set()
        self.failed: dict[str, str] = {}
        self.unreadable: dict[str, str] = {}
        self.left_out: dict[str, str] = {}
        self.skipped: dict[str, str] = {}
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

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection(self) -> None:
        """Stop before any test unless ``hydro_fetch`` is the one of this checkout.

        Nothing before this may touch the search path. pytest writes no report
        for a run stopped before its collection, so the check is not earlier.
        """
        self.collecting = True
        try:
            loaded = importlib.import_module("hydro_fetch").__file__
        except Exception as error:
            self.facts["tested_code"] = f"could not be loaded: {type(error).__name__}: {error}"
            pytest.exit(f"hydro_fetch {self.facts['tested_code']}", returncode=1)
        self.facts["tested_code"] = str(loaded)
        if loaded is None or Path(loaded).resolve() != PACKAGE_FILE:
            self.void = True
            self.facts["expected_code"] = str(PACKAGE_FILE)
            pytest.exit(f"VOID: hydro_fetch was loaded from {loaded}, not {PACKAGE_FILE}", returncode=VOID_STATUS)
        self.own_code = True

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

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.failed:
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
        if self.void:
            verdict = "VOID"
        elif exitstatus == 0 and self.tests and not (self.failed or self.unreadable or not_reached):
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
