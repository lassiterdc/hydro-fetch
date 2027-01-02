#!/usr/bin/env python3
"""Answer whether the stored folder of the site is fit to publish a commit as a version.

    uv run --locked --group docs --python 3.13 python scripts/docs/ready.py \
        --folder DIR --commit SHA --version V --files DIR

It runs in a checkout of the commit. `--folder` is what `build.py` left (`site/`, `files.json`,
`record.json`), `--files` the stored pair of package files with its `SHA256SUMS`. Nothing of the
record is taken on trust that the checkout can tell: the choice for the version is made again, and
the steps of its pages are read again. It passes when all of these hold, and anything absent counts
as failed:

- The folder matches `files.json`, and commit and version are those asked for.
- `uv.lock` of the record is that of the checkout, and its wheel is the stored one.
- The pages of the record are those of the choice, at least one, and each has its file.
- Every step of these pages is recorded as passed, at least one of them carried out by the run.
- The mode is `release`, no page has `stored` results, and no run by hand has expired.

Status 0 means it passed; 1 that it is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

import build
import by_hand
import compare_served
import release_pages
import steps
from passages import without_marks

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from check_package import CheckError  # noqa: E402
from release import ReleaseError, checksums  # noqa: E402


def _expected_steps(root: Path, choice: release_pages.Choice) -> list[tuple[str, str, str]]:
    """Page, name and who carries it out for each step of the chosen pages, read as the run reads them."""
    rows = [row for row in choice.pages if not row.get("made")]
    texts = {row["page"]: without_marks(choice.texts[row["page"]]) for row in rows}
    for name in by_hand.OUTSIDE:
        if (root / name).is_file():
            rows.append({"page": name})
            texts[name] = without_marks((root / name).read_text(encoding="utf-8"))
    return [
        (row["page"], block.name or f"line {block.first + 1}", "person" if block.fate == "by-hand" else "run")
        for row in rows
        # Which files are tracked decides no fate, and the checks of the change have looked at them.
        for block in steps.read(row["page"], texts[row["page"]], root, set(), row.get("start") or ()).blocks
        if block.fate in ("step", "by-hand")
    ]


def _record_problems(root: Path, record: dict, listed: dict, version: str) -> list[str]:
    """What the record of the site lacks against the choice and the steps of the checkout."""
    choice = build.choose(root, build.read_pages(root / "docs"), version)
    problems = []
    names = {row["page"] for row in choice.pages}
    pages = record.get("pages") or {}
    if not pages:
        problems.append("the record has no page")
    if set(pages) != names:
        problems.append(
            f"the pages of the record are not those of version {version}: "
            f"{', '.join(sorted(set(pages) ^ names)) or 'none'}"
        )
    problems += [
        f"{name}: its results are `{origin}`, and a version has none or real ones"
        for name, origin in sorted(pages.items())
        if origin not in ("none", "real")
    ]
    problems += [
        f"{name}: the folder has no file of the page"
        for name in sorted(names)
        if f"{build.address(name)}index.html" not in listed
    ]
    recorded = {(step.get("page"), step.get("name")): step for step in record.get("steps") or []}
    expected = _expected_steps(root, choice)
    for page, name, by in expected:
        step = recorded.get((page, name), {})
        if step.get("outcome") != "passed" or step.get("by") != by:
            problems.append(f"{page}: the step `{name}` is not recorded as passed by the {by}")
    # README.md and CONTRIBUTING.md are no pages of the version, so their steps do not count here.
    if not any(by == "run" for page, _, by in expected if page in names):
        problems.append("the run carried out no step of these pages")
    try:
        build.check_by_hand(root, None, choice, version)
    except build.BuildError as reason:
        problems.append(str(reason))
    return problems


def problems(root: Path, folder: Path, commit: str, version: str, files: Path) -> list[str]:
    """Why `folder` is not fit to publish `commit` as `version`; nothing when it is."""
    try:
        record = compare_served.read_json(folder / "record.json")
        listed = compare_served.read_json(folder / "files.json")
    except compare_served.CompareError as error:
        return [str(error)]
    if not isinstance(record, dict) or not isinstance(listed, dict):
        return [f"{folder}: `record.json` and `files.json` are not the evidence of a site"]
    found = compare_served.differences(folder / "site", listed)

    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    if head.returncode or head.stdout.strip() != commit:
        found.append(f"the checkout is not at the commit {commit}")
    for key, wanted in (("commit", commit), ("version", version), ("mode", "release")):
        if record.get(key) != wanted:
            found.append(f"the {key} of the record is `{record.get(key)}`, not `{wanted}`")
    lock = root / "uv.lock"
    if not lock.is_file() or record.get("lock_digest") != hashlib.sha256(lock.read_bytes()).hexdigest():
        found.append("the record was not built with the `uv.lock` of the checkout")
    try:
        wheel = next(digest for name, digest in checksums(files).items() if name.endswith(".whl"))
    except (ReleaseError, CheckError, OSError) as error:
        found.append(f"the stored package files: {error}")
    else:
        if record.get("wheel") != wheel:
            found.append("the steps ran with another wheel than the one to be published")
    try:
        found += _record_problems(root, record, listed, version)
    except (build.BuildError, OSError) as error:
        found.append(str(error))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--folder", required=True, type=Path, help="the stored folder of the site and its evidence")
    parser.add_argument("--commit", required=True, help="the commit to be published")
    parser.add_argument("--version", required=True, help="the version to be published; a leading `v` is dropped")
    parser.add_argument("--files", required=True, type=Path, help="the stored package files")
    given = parser.parse_args(argv)
    version = given.version.removeprefix("v")
    if found := problems(ROOT, given.folder, given.commit, version, given.files):
        print("ready: version {} is refused\n{}".format(version, "\n".join(found)), file=sys.stderr)
        return 1
    print(f"ready: version {version} can be published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
