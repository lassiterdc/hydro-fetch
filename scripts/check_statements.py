#!/usr/bin/env python3
"""Compare what the repository and its package files say about a release.

    check_statements.py                  the files of the checkout agree with each other
    check_statements.py --tag TAG        and with the tag; no package file is needed
    check_statements.py --files DIR      and the text inside both package files agrees too
    check_statements.py --as-release     judge the commit as if it were a release
    check_statements.py --rev REV        judge the files of another commit

The statements are the version, the date, the licence, the identifier, whether this is a trial,
the licence of version 0.1.0 and the licences of the locked libraries. Each refusal is one line
that begins with the statement.

Status 0 means all agree, 1 that something is refused, 2 that nothing could be judged.
"""

from __future__ import annotations

import argparse
import datetime
import email
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

import yaml
from check_package import CheckError, library_name, pair, wheel_files
from release import is_trial

ROOT = Path(__file__).resolve().parent.parent
CITATION = "CITATION.cff"
HISTORY = "HISTORY.md"
PAGES = ("README.md", "docs/index.md")
LICENCE = "AGPL-3.0-or-later"
TRIAL_MESSAGE = "This is a trial release. Do not cite it."
FIRST_RELEASE = "0.1.0 was published under the MIT licence"
IDENTIFIER = re.compile(r"10\.5281/zenodo\.\d+")
# The identifier of the software as a whole. It names no version, so a trial may state it.
SOFTWARE_IDENTIFIER = "10.5281/zenodo.25849674"
HEADING = re.compile(r"## (\S+) - (\d{4}-\d{2}-\d{2})")

# Licences of a library that may be used together with ours.
ACCEPTED_LICENCES = frozenset(
    {
        "0BSD",
        "Apache License 2.0",
        "Apache License Version 2.0",
        "Apache License, Version 2.0",
        "Apache Software License",
        "Apache-2.0",
        "BSD",
        "BSD License",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "CC0-1.0",
        "MIT",
        "MIT License",
        "MIT-0",
        "MPL-2.0",
        "Mozilla Public License 2.0 (MPL 2.0)",
        "PSF-2.0",
        "Zlib",
    }
)
# Libraries whose own entry is not a plain name, or that are installed on other machines only,
# with the licence each was found to have.
LISTED_LIBRARIES = {
    "click-plugins": "BSD-3-Clause",
    "cligj": "BSD-3-Clause",
    "conda-inject": "MIT",
    "docutils": "public domain, BSD-2-Clause and GPL-3.0-or-later",
    "eccodeslib": "Apache-2.0",
    "eckitlib": "Apache-2.0",
    "importlib-metadata": "Apache-2.0",
    "lazy-importer": "Apache-2.0",
    "msgspec": "BSD-3-Clause",
    "nbformat": "BSD-3-Clause",
    "pyogrio": "MIT",
    "pyreadline3": "BSD-3-Clause",
    "rioxarray": "Apache-2.0",
    "snakemake-interface-common": "MIT",
    "snakemake-interface-logger-plugins": "MIT",
    "snakemake-interface-report-plugins": "MIT",
    "snakemake-interface-scheduler-plugins": "MIT",
    "snakemake-interface-storage-plugins": "MIT",
    "throttler": "MIT",
    "traitlets": "BSD-3-Clause",
    "zipp": "MIT",
}


class CannotJudgeError(Exception):
    pass


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        raise CannotJudgeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def read(path: str, rev: str | None) -> str:
    """A file of the checkout, or of the commit `rev`."""
    if rev is not None:
        return git("show", f"{rev}:{path}")
    return (ROOT / path).read_text(encoding="utf-8")


def installed_licences() -> dict[str, str]:
    """The licence of every installed library, as `pip-licenses` reads it."""
    command = [sys.executable, "-m", "piplicenses", "--with-system", "--format=json"]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise CannotJudgeError(f"pip-licenses: {done.stderr.strip()}")
    return {library_name(entry["Name"]): entry["License"] for entry in json.loads(done.stdout)}


def locked_libraries(lock: str) -> set[str]:
    """Every library `uv.lock` installs with the package, on any machine."""
    packages: dict[str, list[dict]] = {}
    for package in tomllib.loads(lock)["package"]:
        packages.setdefault(package["name"], []).append(package)
    waiting = [("hydro-fetch", None)]
    seen = set(waiting)
    while waiting:
        name, extra = waiting.pop()
        for package in packages[name]:
            if extra is None:
                needed = package.get("dependencies", [])
            else:
                needed = package.get("optional-dependencies", {}).get(extra, [])
            for dependency in needed:
                for wanted in (None, *dependency.get("extra", [])):
                    if (dependency["name"], wanted) not in seen:
                        seen.add((dependency["name"], wanted))
                        waiting.append((dependency["name"], wanted))
    return {library_name(name) for name, _ in seen} - {"hydro-fetch"}


def library_problems(lock: str) -> list[str]:
    found = installed_licences()
    problems = []
    for name in sorted(locked_libraries(lock) - LISTED_LIBRARIES.keys()):
        if name not in found:
            problems.append(f"licences of libraries: {name} is not installed here and not listed")
        elif not all(part.strip() in ACCEPTED_LICENCES for part in re.split(r";| AND ", found[name])):
            entry = " ".join(found[name].split())[:80]
            problems.append(f"licences of libraries: {name} has a licence that is not listed: {entry}")
    return problems


def form_problems(citation: str) -> list[str]:
    """`CITATION.cff` against the published schema of its format."""
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-citation-") as folder:
        file = Path(folder) / CITATION
        file.write_text(citation, encoding="utf-8")
        command = [sys.executable, "-m", "check_jsonschema", "--builtin-schema", "vendor.citation-file-format"]
        done = subprocess.run([*command, "--default-filetype", "yaml", str(file)], capture_output=True, text=True)
    if done.returncode == 0:
        return []
    if done.returncode != 1:
        raise CannotJudgeError(f"check-jsonschema: {done.stderr.strip()}")
    return [f"form: {CITATION} does not follow its format: {' '.join(done.stdout.split())}"]


def package_texts(folder: Path) -> list[tuple[str, email.message.Message]]:
    """The metadata inside the wheel and the source file in `folder`."""
    wheel, source = pair(folder)
    metadata = next((text for name, text in wheel_files(wheel).items() if name.endswith(".dist-info/METADATA")), None)
    with tarfile.open(source) as archive:
        top = [member for member in archive.getmembers() if re.fullmatch(r"[^/]+/PKG-INFO", member.name)]
        info = archive.extractfile(top[0]).read() if top else None
    if metadata is None or info is None:
        raise CannotJudgeError(f"{folder}: a package file holds no metadata")
    return [
        (label, email.message_from_string(text.decode("utf-8")))
        for label, text in (("wheel", metadata), ("source file", info))
    ]


def judge(rev: str | None, tag: str | None, files: Path | None, as_release: bool) -> list[str]:
    """The refusals, each one line."""
    citation_text = read(CITATION, rev)
    citation = yaml.safe_load(citation_text)
    if not isinstance(citation, dict):
        raise CannotJudgeError(f"{CITATION}: not a mapping")
    pages = {path: read(path, rev) for path in PAGES}
    packages = [] if files is None else package_texts(files)
    version = str(citation.get("version"))
    trial = is_trial(version) and not as_release
    problems = form_problems(citation_text)

    # Version and date: the citation file, the newest heading of the history, the tag.
    newest = next((line for line in read(HISTORY, rev).splitlines() if line.startswith("## ")), "")
    heading = HEADING.fullmatch(newest.rstrip())
    released = str(citation.get("date-released"))
    if heading is None:
        problems.append(f"version: the newest heading of {HISTORY} is not `## VERSION - YYYY-MM-DD`")
    else:
        if heading[1] != version:
            problems.append(f"version: {CITATION} states {version}, {HISTORY} {heading[1]}")
        if heading[2] != released:
            problems.append(f"date: {CITATION} states {released}, {HISTORY} {heading[2]}")
    if tag is not None:
        if tag != f"v{version}":
            problems.append(f"version: the tag {tag} is not that of {CITATION}, which states {version}")
        day = git("for-each-ref", "--format=%(creatordate:short)", f"refs/tags/{tag}").strip()
        if not day:
            raise CannotJudgeError(f"there is no tag {tag}")
        try:
            late = datetime.date.fromisoformat(released) > datetime.date.fromisoformat(day)
        except ValueError:
            problems.append(f"date: {CITATION} states no date: {released}")
        else:
            if late:
                problems.append(f"date: {released} is after {day}, the day of the tag")
        if not as_release:
            for label, metadata in packages:
                if metadata["Version"] != version:
                    problems.append(f"version: the {label} is {metadata['Version']}, {CITATION} states {version}")

    # Licence.
    licence_text = " ".join(read("LICENSE", rev).split()[:10])
    if not licence_text.startswith("GNU AFFERO GENERAL PUBLIC LICENSE Version 3"):
        problems.append("licence: LICENSE is not the text of the GNU Affero General Public License 3")
    declared = tomllib.loads(read("pyproject.toml", rev))["project"].get("license")
    if declared != LICENCE:
        problems.append(f"licence: pyproject.toml declares {declared}, not {LICENCE}")
    if citation.get("license") != LICENCE:
        problems.append(f"licence: {CITATION} states {citation.get('license')}, not {LICENCE}")
    problems += [f"licence: {path} does not name {LICENCE}" for path, text in pages.items() if LICENCE not in text]
    for label, metadata in packages:
        if metadata["License-Expression"] != LICENCE:
            problems.append(f"licence: the {label} states {metadata['License-Expression']}, not {LICENCE}")

    # Identifier: a release states it in all places. A trial may state the identifier of the
    # software as a whole, which names no version, and no other.
    identifier = citation.get("doi")
    wanted = {identifier} if identifier else set()
    stated = {CITATION: wanted} | {path: set(IDENTIFIER.findall(text)) for path, text in pages.items()}
    stated |= {
        f"the description in the {label}": set(IDENTIFIER.findall(metadata.get_payload()))
        for label, metadata in packages
    }
    for place, found in stated.items():
        if trial and found - {SOFTWARE_IDENTIFIER}:
            other = ", ".join(sorted(found - {SOFTWARE_IDENTIFIER}))
            problems.append(f"identifier: a trial states none but that of the software, {place} states {other}")
        elif not trial and not found:
            problems.append("identifier: missing")
        elif not trial and wanted and found != wanted:
            problems.append(f"identifier: {place} states {', '.join(sorted(found))}, not {identifier}")

    # Trial.
    message = str(citation.get("message"))
    if trial and TRIAL_MESSAGE not in message:
        problems.append(f"trial: the message of {CITATION} is not `{TRIAL_MESSAGE}`")
    if not trial and TRIAL_MESSAGE in message:
        problems.append(f"trial: {CITATION} says it is a trial, and {version} is judged as a release")
    if is_trial(version) and as_release:
        problems.append(f"trial: {version} is the number of a trial")
    if tag is not None and is_trial(tag) != is_trial(version):
        problems.append(f"trial: of the tag {tag} and the version {version} only one is a trial")

    if FIRST_RELEASE not in " ".join(pages["README.md"].split()):
        problems.append(f"0.1.0: README.md does not say that {FIRST_RELEASE}")
    problems += library_problems(read("uv.lock", rev))
    return list(dict.fromkeys(problems))


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--tag", help="compare with this tag as well")
    parser.add_argument("--files", type=Path, metavar="DIR", help="compare the package files in DIR as well")
    parser.add_argument("--as-release", action="store_true", help="judge as a release")
    parser.add_argument("--rev", help="judge the files of this commit")
    options = parser.parse_args(arguments)
    try:
        problems = judge(options.rev, options.tag, options.files, options.as_release)
    except (
        CannotJudgeError,
        CheckError,
        OSError,
        ValueError,
        KeyError,
        yaml.YAMLError,
        tarfile.TarError,
        zipfile.BadZipFile,
    ) as error:
        print(f"could not judge: {error}", file=sys.stderr)
        return 2
    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
