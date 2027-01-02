#!/usr/bin/env python3
"""Run the checks of this repository, on a laptop and on GitHub.

    check.py               every step
    check.py STEP ...      the named steps: style, tests, corpus, docs, scan, package, forms, history, statements

It needs only Python and `uv`; the libraries of a step come from `uv.lock`. Test reports are left
in `build/reports/`. To run the tests on another Python, set `UV_PYTHON`.

The step `docs` runs the steps of the pages with the wheel in `--files DIR`, and without it builds
one; on GitHub it builds none. On a version tag it builds the site of that version.

Status 0 means every step passed, 1 that a step failed, 2 that a step is not known.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_package import CheckError  # noqa: E402
from check_package import build as build_package  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REPORTS = "build/reports"
OLD_CODE = "_old_code_to_refactor"
# A command in a workflow that installs or adds libraries by name; they belong in `uv.lock`.
NAMES_A_LIBRARY = re.compile(
    r"\b(pip3?|pipx|conda|mamba|apt|apt-get)(\s+-\S+)*\s+install\b"  # options may stand before `install`
    r"|\buv(\s+-\S+)*\s+(pip|add|tool)\b|\buvx\b|--with(-requirements)?[ =]"
)


class StepError(Exception):
    """Why a step did not pass."""


def run(*command: str) -> None:
    shown = " ".join(command)
    print(f"+ {shown}", flush=True)
    status = subprocess.run(command, cwd=ROOT).returncode
    if status:
        raise StepError(f"`{shown}` ended with status {status}")


def uv(*command: str) -> None:
    run("uv", "run", "--locked", *command)


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if done.returncode and check:
        raise StepError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return "" if done.returncode else done.stdout.strip()


def current_branch() -> str:
    """The branch that is checked out, or nothing for a single commit."""
    return git("symbolic-ref", "-q", "--short", "HEAD", check=False)


def check_workflows() -> None:
    """No workflow names a library."""
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    if not workflows:
        raise StepError("there is no workflow to look at")
    found = []
    for path in workflows:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.lstrip().startswith("#") and NAMES_A_LIBRARY.search(line):
                found.append(f"{path.name}:{number}: {line.strip()}")
    if found:
        raise StepError("a workflow names a library; take it from `uv.lock`:\n" + "\n".join(found))


def style(args: argparse.Namespace) -> None:
    if not git("ls-files", "--", "*.py", f":(exclude){OLD_CODE}"):
        raise StepError("there is no Python file to look at")
    # Python files only: the code samples in the documentation are not formatted.
    only = ("--extend-exclude", f"{OLD_CODE},*.md")
    uv("--extra", "check", "ruff", "check", *only, ".")
    uv("--extra", "check", "ruff", "format", "--check", *only, ".")
    check_workflows()


def tests(args: argparse.Namespace) -> None:
    uv("--extra", "test", "pytest", f"--junitxml={REPORTS}/tests.xml")


def corpus(args: argparse.Namespace) -> None:
    """What runs in the locked environments of the comparison tests."""
    locked = ("python", "-m", "hydro_fetch.equivalence.environment", "run")
    report = f"{REPORTS}/corpus.xml"
    github = ["--github"] if os.environ.get("GITHUB_ACTIONS") else []
    try:
        uv(*locked, "--", "-m", "pytest", "tests/equivalence/corpus", "-q", f"--junitxml={report}")
    finally:
        uv(*locked, "--", "scripts/list_test_outcomes.py", "--facts", *github, report)
    pytest = ("--", "-m", "pytest", "-q")
    # The old environment first: a test of the folder is skipped until that one is built.
    old_report = f"--junitxml={REPORTS}/time-zones-old.xml"
    uv(*locked, "--old", *pytest, "tests/equivalence/locked/test_time_zones.py", old_report)
    uv(*locked, *pytest, "tests/equivalence/locked", f"--junitxml={REPORTS}/locked.xml")
    if current_branch() == "main":
        uv(*locked, "--", "-m", "hydro_fetch.equivalence.release_check")


def wheel_folder(given: str | None, scratch: Path) -> str:
    """The folder of the wheel that runs the steps of the pages: `given`, or one built into `scratch`."""
    if given:
        return given
    if os.environ.get("GITHUB_ACTIONS"):
        raise StepError("on GitHub no wheel is built here; `--files DIR` names that of the job `package`")
    try:
        build_package(scratch, "--wheel")
    except CheckError as error:
        raise StepError(str(error)) from error
    return str(scratch)


def docs(args: argparse.Namespace) -> None:
    """Every part of the documentation checks. All of them run; a failed one fails the step."""
    group = ("--group", "docs", "--python", "3.13")
    ref = os.environ.get("GITHUB_REF", "")
    # The tag of a version, for which the site of that version is built and its steps ask the sources.
    tag = ref.removeprefix("refs/tags/") if ref.startswith("refs/tags/v") else None
    failed = []
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-wheel-") as scratch:
        parts = [(*group, "--extra", "test", "python", "-m", "pytest", "-q", "tests/documentation")]
        try:
            files = wheel_folder(args.files, Path(scratch))
        except StepError as reason:
            failed.append(str(reason))
        else:
            version = ("--version", tag) if tag else ()
            parts.append((*group, "python", "scripts/docs/build.py", "--files", files, *version))
        if not tag:
            # What a release of this commit would refuse; it is said and fails nothing.
            parts.append((*group, "python", "scripts/docs/build.py", "--report-release"))
        parts += [
            (*group, "python", "scripts/docs/kinds.py"),
            (*group, "python", "scripts/docs/text_check.py"),
            (*group, "python", "scripts/docs/repeats.py"),
            (*group, "python", "scripts/docs/review.py", "check"),
        ]
        try:
            base = accepted_base()
        except StepError as reason:
            failed.append(str(reason))
        else:
            against = ("--base", base) if base else ()
            parts.append((*group, "python", "scripts/docs/changes.py", *against))
        for part in parts:
            try:
                uv(*part)
            except StepError as reason:
                failed.append(str(reason))
    if failed:
        raise StepError("\n".join(failed))


def scan(args: argparse.Namespace) -> None:
    private = ["--require-private"] if args.require_private else []
    run(sys.executable, "scripts/scan_private.py", *private)


def package(args: argparse.Namespace) -> None:
    output = ["--output", args.output] if args.output else []
    run(sys.executable, "scripts/check_package.py", *output)


def release_tags(*args: str, check: bool = True) -> list[str]:
    """The release tags, the last version first; a trial is not a release."""
    tags = git("tag", "--list", "v*", "--sort=-version:refname", *args, check=check).split()
    return [tag for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]


def accepted_base() -> str | None:
    """The commit whose forms and value statements count as accepted, if there is one."""
    event_file = os.environ.get("GITHUB_EVENT_PATH")
    event = json.loads(Path(event_file).read_text(encoding="utf-8")) if event_file else {}
    if "pull_request" in event:
        return event["pull_request"]["base"]["sha"]
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/"):
        tag = ref.removeprefix("refs/tags/")
        earlier = release_tags("--merged", f"{tag}^", check=False)  # fails for a first commit
        return earlier[0] if earlier else None
    if ref in ("refs/heads/develop", "refs/heads/main"):
        before = event.get("before", "")
        return before if before.strip("0") else None  # all zeros: the branch is new
    branch = current_branch()
    return git("merge-base", "HEAD", f"origin/{branch if branch in ('develop', 'main') else 'develop'}")


def forms(args: argparse.Namespace) -> None:
    base = accepted_base()
    against = ["--base", base] if base else []
    uv("python", "scripts/check_profile_diff.py", *against)
    uv("python", "scripts/check_value_versions.py", *against)


def history(args: argparse.Namespace) -> None:
    """On `develop`, and for a pull request into it, the last release is part of the history."""
    if (os.environ.get("GITHUB_BASE_REF") or current_branch()) != "develop":
        print("this is not `develop`; nothing is asked of its history")
        return
    releases = release_tags()
    if not releases:
        raise StepError("there is no release tag to look for; fetch the tags")
    if subprocess.run(["git", "merge-base", "--is-ancestor", releases[0], "HEAD"], cwd=ROOT).returncode:
        raise StepError(f"the release {releases[0]} is not part of this history; merge `main` into `develop`")


def statements(args: argparse.Namespace) -> None:
    uv("--extra", "check", "python", "scripts/check_statements.py")


STEPS = {step.__name__: step for step in (style, tests, corpus, docs, scan, package, forms, history, statements)}


def report_missing_hook() -> None:
    configured = git("config", "--get", "core.hooksPath", check=False)
    if not configured or (ROOT / Path(configured).expanduser()).resolve() != (ROOT / ".githooks").resolve():
        print("the pre-push hook is not switched on; run: git config core.hooksPath .githooks")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("steps", nargs="*", metavar="STEP", help=", ".join(STEPS))
    parser.add_argument("--require-private", action="store_true", help="fail the scan without the private patterns")
    parser.add_argument("--output", metavar="DIR", help="keep the package files and their checksums there")
    parser.add_argument("--files", metavar="DIR", help="the folder of the wheel that runs the steps of the pages")
    args = parser.parse_args(argv)
    unknown = [name for name in args.steps if name not in STEPS]
    if unknown:
        parser.error(f"unknown step: {', '.join(unknown)}")

    names = args.steps or list(STEPS)
    failed = []
    for name in names:
        print(f"== {name}", flush=True)
        try:
            STEPS[name](args)
        except StepError as reason:
            print(f"{name}: {reason}", flush=True)
            failed.append(name)
    if not os.environ.get("GITHUB_ACTIONS"):
        report_missing_hook()
    print(f"failed: {', '.join(failed)}" if failed else f"passed: {', '.join(names)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
