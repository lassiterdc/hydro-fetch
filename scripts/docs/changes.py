#!/usr/bin/env python3
"""List what changed in the made pages between two commits.

The pages of each commit are made by the code of that commit, in a copy of its files, and compared
line by line. A base without `reference.py` has no made pages.

    uv run --locked --group docs --python 3.13 python scripts/docs/changes.py --base COMMIT

The list is printed and written to `build/reports/reference-changes-{base}-{head}.md`. Status 0
means it was written, 1 that the pages of a commit could not be made.
"""

from __future__ import annotations

import argparse
import difflib
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORTS = Path("build/reports")
_ANCHOR = re.compile(r'<a id="([^"]*)"></a>$')
# Run in the copy of a commit, so that its own code makes its pages.
_MAKE = "import sys, pathlib, reference; reference.write(pathlib.Path(sys.argv[1]), [], True)"


class ChangesError(Exception):
    """Why the list cannot be written."""


def _git(root: Path, *args: str) -> bytes:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if done.returncode:
        raise ChangesError(f"git {' '.join(args)}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def _commit(root: Path, rev: str) -> str:
    return _git(root, "rev-parse", "--verify", f"{rev}^{{commit}}").decode().strip()


def made_pages(root: Path, commit: str) -> dict[str, str]:
    """The made pages of `commit`, each by its name; none when it has no `reference.py`."""
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-changes-") as scratch:
        tree, out = Path(scratch) / "tree", Path(scratch) / "pages"
        with tarfile.open(fileobj=io.BytesIO(_git(root, "archive", "--format=tar", commit))) as archive:
            archive.extractall(tree, filter="data")
        scripts = tree / "scripts" / "docs"
        if not (scripts / "reference.py").is_file():
            return {}
        out.mkdir()
        # A fixed hash seed: the same commit gives the same text.
        env = os.environ | {"PYTHONPATH": os.pathsep.join([str(tree / "src"), str(scripts)]), "PYTHONHASHSEED": "0"}
        done = subprocess.run(
            [sys.executable, "-B", "-c", _MAKE, str(out)], cwd=tree, env=env, capture_output=True, text=True
        )
        if done.returncode:
            raise ChangesError(f"the pages of {commit} cannot be made:\n{done.stderr.strip()}")
        return {path.relative_to(out).as_posix(): path.read_text(encoding="utf-8") for path in out.rglob("*.md")}


def _lines(page: str) -> tuple[list[str], list[str]]:
    """The lines of a page that show something, and the entry each belongs to."""
    lines, entries, entry = [], [], ""
    for line in page.splitlines():
        if anchor := _ANCHOR.match(line):
            entry = anchor[1]
        elif line.strip():
            lines.append(line.removeprefix("- "))
            entries.append(entry)
    return lines, entries


def _page_changes(page: str, before: str, after: str) -> list[str]:
    old, old_entries = _lines(before)
    new, new_entries = _lines(after)

    def change(entry: str, text: str) -> str:
        return f"- {page}, {entry}: {text}" if entry else f"- {page}: {text}"

    found = []
    for tag, i, i_end, j, j_end in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace" and i_end - i == j_end - j:
            found += [
                change(new_entries[b], f"{old[a]} → {new[b]}")
                for a, b in zip(range(i, i_end), range(j, j_end), strict=True)
            ]
            continue
        found += [change(old_entries[a], f"removed: {old[a]}") for a in range(i, i_end)]
        found += [change(new_entries[b], f"added: {new[b]}") for b in range(j, j_end)]
    return found


def difference(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """One line for each change between two sets of made pages."""
    found = []
    for page in sorted(before.keys() | after.keys()):
        if page not in before:
            found.append(f"- {page}: new page")
        elif page not in after:
            found.append(f"- {page}: removed page")
        else:
            found += _page_changes(page, before[page], after[page])
    return found


def write(root: Path = ROOT, base: str | None = None, head: str = "HEAD") -> Path:
    """Write the list of changes from `base` to `head`; without `base`, every page is new."""
    head = _commit(root, head)
    base = None if base is None else _commit(root, base)
    found = difference(made_pages(root, base) if base else {}, made_pages(root, head))
    old, new = base[:12] if base else "none", head[:12]
    report = root / REPORTS / f"reference-changes-{old}-{new}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    body = found or ["The made pages are the same."]
    lines = ["# Changes of the made pages", "", f"From `{old}` to `{new}`.", "", *body, ""]
    report.write_text("\n".join(lines), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base", help="the commit to compare with; without it every page counts as new")
    parser.add_argument("--head", default="HEAD", help="the commit with the changes")
    args = parser.parse_args(argv)
    try:
        report = write(ROOT, args.base, args.head)
    except ChangesError as reason:
        print(f"the changes of the made pages cannot be listed:\n{reason}", file=sys.stderr)
        return 1
    print(report.read_text(encoding="utf-8"))
    print(f"written to {report.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
