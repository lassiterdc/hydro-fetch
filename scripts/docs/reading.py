#!/usr/bin/env python3
"""Check that the pages of this commit have been read, with every question answered.

    reading.py pages --output DIR     write the pages as readers see them, for a reader
    reading.py check [--tag TAG]      a reading of these pages stands in `docs/readings.yaml`

The pages are the written pages and the made pages as they are before the site program, and the
README and the file for contributors, all without the marks of passages. A record names the digest
of these pages, so a changed page makes it void and a commit that adds only the record does not.

    uv run --locked --group docs --python 3.13 python scripts/docs/reading.py check

With the tag of a trial version a missing or void reading is only reported. Status 0 means the pages
have a reading or it is only reported; 1 that they have none or the pages could not be made.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import build
import reference
import yaml
from passages import FENCE_OR_MARK

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from release import is_trial  # noqa: E402

READINGS = Path("docs", "readings.yaml")
RECORD_KEYS = {"commit", "pages", "by", "date", "questions"}
QUESTION_KEYS = {"place", "question", "answer"}


def _as_seen(source: Path) -> str:
    """The text of a page without its marks. Unlike `passages.without_marks` it keeps no line for
    each line of a mark, so a longer mark is no change of the page."""
    return FENCE_OR_MARK.sub(lambda match: match["code"] or "", source.read_text(encoding="utf-8"))


def write_pages(root: Path, target: Path, sources: reference.Sources | None = None) -> str:
    """Write the pages of the repository in `root` into the empty folder `target`; return their digest."""
    docs = root / "docs"
    pages = build.read_pages(docs)
    build.write_copy(docs, target, pages)
    written = [page["page"] for page in pages if not page.get("made")]
    for name in written:
        (target / name).write_text(_as_seen(docs / name), encoding="utf-8")
    made = reference.write(target, written, len(written) < len(pages), sources)
    build.write_menus(target, pages, made)
    for name in ("README.md", "CONTRIBUTING.md"):
        if (root / name).is_file():
            (target / name).write_text(_as_seen(root / name), encoding="utf-8")
    digest = hashlib.sha256()
    for path in sorted(target.rglob("*"), key=lambda path: path.relative_to(target).as_posix()):
        if path.is_file():
            content = path.read_bytes()
            digest.update(f"{path.relative_to(target).as_posix()}\0{len(content)}\0".encode())
            digest.update(content)
    return digest.hexdigest()


def _record_problems(record: object) -> bool:
    """Whether a record of `readings.yaml` lacks its form."""
    if not isinstance(record, dict) or set(record) != RECORD_KEYS or not isinstance(record["questions"], list):
        return True
    if not all(record[key] for key in RECORD_KEYS - {"questions"}):
        return True
    return not all(
        isinstance(one, dict) and set(one) <= QUESTION_KEYS and one.get("place") and one.get("question")
        for one in record["questions"]
    )


def check(root: Path = ROOT, sources: reference.Sources | None = None) -> list[str]:
    """What is wrong with the readings of the pages as they are now."""
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-reading-") as scratch:
        digest = write_pages(root, Path(scratch), sources)
    path = root / READINGS
    records = (yaml.safe_load(path.read_text(encoding="utf-8")) or []) if path.is_file() else []
    if problems := [
        f"readings.yaml: a record has {', '.join(sorted(RECORD_KEYS))}, and each question a `place` "
        f"and a `question`: {record}"
        for record in records
        if _record_problems(record)
    ]:
        return problems
    found = [record for record in records if record["pages"] == digest]
    if not found:
        return [f"readings.yaml: no reading of these pages, whose digest is {digest}"]
    return [
        f"readings.yaml: {one['place']}: no answer to: {one['question']}"
        for record in found
        for one in record["questions"]
        if not str(one.get("answer") or "").strip()
    ]


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pages").add_argument("--output", required=True, type=Path, metavar="DIR")
    commands.add_parser("check").add_argument("--tag")
    args = parser.parse_args(argv)
    try:
        if args.command == "pages":
            args.output.mkdir(parents=True, exist_ok=True)
            if any(args.output.iterdir()):
                print(f"{args.output} is not empty", file=sys.stderr)
                return 1
            print(write_pages(root, args.output))
            return 0
        problems = check(root)
    except (build.BuildError, reference.RefusedError) as reason:
        print(f"the pages cannot be made:\n{reason}", file=sys.stderr)
        return 1
    if not problems:
        print("the pages have a reading, and every question in it is answered")
        return 0
    trial = args.tag is not None and is_trial(args.tag)
    print("\n".join(f"reported: {line}" if trial else line for line in problems))
    return 0 if trial else 1


if __name__ == "__main__":
    # The made pages list some things in the order of a set; a fixed seed gives one text per commit.
    if os.environ.get("PYTHONHASHSEED") != "0":
        sys.exit(subprocess.run([sys.executable, *sys.argv], env=os.environ | {"PYTHONHASHSEED": "0"}).returncode)
    sys.exit(main())
