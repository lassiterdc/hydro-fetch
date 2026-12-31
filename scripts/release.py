#!/usr/bin/env python3
"""The steps of publishing a version that `publish.yml` cannot do in one line.

    release.py conditions --tag TAG                the tag is a version and its commit is in `main`
    release.py checksums --files DIR               the stored pair is complete and unchanged
    release.py record --reports DIR                the test runs passed as whole runs
    release.py compare --site SITE --tag TAG --files DIR --upload DIR
    release.py install --tag TAG --files DIR       install from the test site and try the package
    release.py notes --tag TAG --reports DIR --output FILE

`compare` reads the checksums the site lists. A file the site already holds with the same checksum
is passed over, the others are copied into the folder to upload, and any other file there stops.

It needs only Python; `install` also needs `uv`. Status 0 means done, 1 that the step is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

from check_package import CheckError, pair
from list_test_outcomes import read_lines

ROOT = Path(__file__).resolve().parent.parent
USE_PACKAGE = ROOT / "scripts" / "use_package.py"
SYSTEMS = "tests/equivalence/register/systems.toml"
PROJECT = "hydro-fetch"
SITES = {"testpypi": "https://test.pypi.org", "pypi": "https://pypi.org"}
VERSION_TAG = re.compile(r"v\d+\.\d+\.\d+(rc\d+)?")


class ReleaseError(Exception):
    pass


def is_trial(version: str) -> bool:
    return re.search(r"rc\d+$", version) is not None


def run(*command: str | Path, cwd: Path = ROOT) -> None:
    shown = " ".join(map(str, command))
    print(f"+ {shown}", flush=True)
    if subprocess.run([str(part) for part in command], cwd=cwd).returncode:
        raise ReleaseError(f"`{shown}` failed")


def output(name: str, value: str) -> None:
    """Print a value and hand it to the later steps of the job."""
    print(f"{name}={value}")
    if target := os.environ.get("GITHUB_OUTPUT"):
        with open(target, "a", encoding="utf-8") as file:
            file.write(f"{name}={value}\n")


def conditions(tag: str) -> None:
    if not VERSION_TAG.fullmatch(tag):
        raise ReleaseError(f"{tag} is not a version tag such as v1.2.3 or v1.2.3rc1")
    command = ["git", "merge-base", "--is-ancestor", f"refs/tags/{tag}", "refs/remotes/origin/main"]
    if subprocess.run(command, cwd=ROOT).returncode:
        raise ReleaseError(f"the commit of {tag} is not in `main`")
    output("trial", "true" if is_trial(tag) else "false")


def checksums(files: Path) -> dict[str, str]:
    """The checksum of each file of the stored pair, compared with `SHA256SUMS`."""
    found = {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in pair(files)}
    listed = {}
    for line in (files / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    if found != listed:
        raise ReleaseError(f"{files}: the files and SHA256SUMS differ")
    return found


def reports(folder: Path) -> list[dict[str, str]]:
    """The run records of the whole test runs below `folder`; every one has to be a pass."""
    records = []
    for path in sorted(folder.rglob("tests.xml")):
        properties = ElementTree.parse(path).getroot().iter("property")
        record = {entry.get("name", ""): entry.get("value", "") for entry in properties}
        if record.get("verdict") != "pass" or record.get("whole") != "yes":
            raise ReleaseError(
                f"{path}: verdict {record.get('verdict')}, whole run {record.get('whole')}; a whole run that "
                "passed is needed"
            )
        records.append(record)
    if not records:
        raise ReleaseError(f"{folder}: holds no test report")
    return records


def skipped_tests(folder: Path) -> list[str]:
    """The skipped tests of every report below `folder`, once the whole runs are seen to have passed."""
    found = {line for record in reports(folder) for line in record.get("skipped", "").splitlines() if line}
    for path in folder.rglob("*.xml"):
        if path.name != "tests.xml":  # a report of some of the tests has no run record
            found.update(line.removeprefix("skipped ") for line in read_lines(path) if line.startswith("skipped "))
    return sorted(found)


def listed_files(site: str, version: str) -> dict[str, str]:
    """The files the site lists for this version, with their checksums."""
    address = f"{SITES[site]}/pypi/{PROJECT}/{version}/json"
    try:
        with urllib.request.urlopen(address, timeout=60) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise ReleaseError(f"{address}: {error}") from error
    except (urllib.error.URLError, ValueError) as error:
        raise ReleaseError(f"{address}: {error}") from error
    return {entry["filename"]: entry["digests"]["sha256"] for entry in data["urls"]}


def missing_files(site: str, version: str, files: Path) -> list[str]:
    """The files of the stored pair the site does not hold yet."""
    stored = checksums(files)
    listed = listed_files(site, version)
    if other := sorted(name for name, digest in listed.items() if stored.get(name) != digest):
        raise ReleaseError(f"{site} holds another file for {version}: {', '.join(other)}")
    return sorted(stored.keys() - listed.keys())


def compare(site: str, version: str, files: Path, upload: Path) -> None:
    missing = missing_files(site, version, files)
    upload.mkdir(parents=True, exist_ok=True)
    for name in missing:
        shutil.copyfile(files / name, upload / name)
    output("upload", "true" if missing else "false")


def install(version: str, files: Path, attempts: int = 20, pause: float = 30.0) -> None:
    """Install from the test site, once with the newest libraries and once with the locked ones."""
    # The site lists a new upload only after a moment, so ask again before giving up.
    for _ in range(attempts - 1):
        if not missing_files("testpypi", version, files):
            break
        time.sleep(pause)
    if missing := missing_files("testpypi", version, files):
        raise ReleaseError(f"testpypi does not list {', '.join(missing)}")
    wanted = f"{PROJECT}=={version}"
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-install-") as scratch:
        locked = Path(scratch) / "locked.txt"
        run("uv", "export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "--output-file", locked)
        for label, versions in (("newest", None), ("locked", locked)):
            folder = Path(scratch) / label
            folder.mkdir()
            python = folder / "env/bin/python"
            run("uv", "venv", "--quiet", folder / "env", cwd=folder)
            pip = ("uv", "pip", "install", "--python", python)
            if versions:
                run(*pip, "--require-hashes", "-r", versions, cwd=folder)
            # Our package from the test site and nothing else from there; anyone can upload to it.
            index = f"{SITES['testpypi']}/simple/"
            run(*pip, "--no-deps", "--index-url", index, "--refresh-package", PROJECT, wanted, cwd=folder)
            if versions is None:
                run(*pip, wanted, cwd=folder)
            run("uv", "pip", "check", "--python", python, cwd=folder)
            run(python, "-I", USE_PACKAGE, cwd=folder)


def notes(tag: str, folder: Path, target: Path) -> None:
    systems = tomllib.loads((ROOT / SYSTEMS).read_text(encoding="utf-8"))["system"]
    lines = ["This is a trial release. Do not cite it.", ""] if is_trial(tag) else []
    lines += ["## Not part of this version", ""]
    lines += [f"- {system['name']}: {system['sentence']}" for system in systems if not system["complete"]]
    lines += ["", "## Skipped tests", ""]
    lines += [f"- `{test}`" for test in skipped_tests(folder)] or ["None."]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)
    options = {
        "conditions": ("--tag",),
        "checksums": ("--files",),
        "record": ("--reports",),
        "compare": ("--site", "--tag", "--files", "--upload"),
        "install": ("--tag", "--files"),
        "notes": ("--tag", "--reports", "--output"),
    }
    for step, names in options.items():
        command = steps.add_parser(step)
        for name in names:
            kind = str if name in ("--site", "--tag") else Path
            command.add_argument(name, required=True, type=kind, choices=SITES if name == "--site" else None)
    given = parser.parse_args(arguments)
    try:
        if given.step == "conditions":
            conditions(given.tag)
        elif given.step == "checksums":
            for name, digest in checksums(given.files).items():
                print(f"{digest}  {name}")
        elif given.step == "record":
            for test in skipped_tests(given.reports):
                print(f"skipped: {test}")
        elif given.step == "compare":
            compare(given.site, given.tag.removeprefix("v"), given.files, given.upload)
        elif given.step == "install":
            install(given.tag.removeprefix("v"), given.files)
        else:
            notes(given.tag, given.reports, given.output)
    except (ReleaseError, CheckError, OSError, ValueError, ElementTree.ParseError) as error:
        print(f"release: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
