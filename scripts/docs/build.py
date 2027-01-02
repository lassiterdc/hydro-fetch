#!/usr/bin/env python3
"""Build the documentation site and check it.

The written pages are copied to a temporary folder, the made pages of `reference.py` are written
beside them, the menus are written into the copy from `docs/pages.yaml`, the marks of passages
are taken out, the steps of the pages are run with the wheel of `--files`, Sphinx builds the copy and the finished folder is checked. It is handed on as
`build/docs/site/` with `contents.json`, `files.json` and `record.json` beside it. Without a
version the site is the development copy, whose steps read the stored files; with one it shows what
`release_pages.py` chooses, and its steps ask the sources. `--without-steps` runs and checks no step,
and the record of the site says so. Every build asks `by_hand.py` about the steps run by hand: one
that is not recorded as successful refuses the site, and an expired run is told to a change and
refuses a version that holds its page.

    uv run --locked --group docs --python 3.13 python scripts/docs/build.py --files DIR [--version V]
    uv run --locked --group docs --python 3.13 python scripts/docs/build.py --without-steps
    uv run --locked --group docs --python 3.13 python scripts/docs/build.py --report-release

Status 0 means the site is built and passed; 1 that it was refused. `--report-release` builds the
choice for a release beside the site, says what would break, and ends with status 0.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import by_hand
import kinds
import reference
import release_pages
import run_pages
import site_check
import sphinx as site_program
import tools
import yaml
from markdown_it import MarkdownIt
from passages import FENCE, FENCE_OR_MARK, OPENER, without_marks  # noqa: F401 (the tests use FENCE_OR_MARK)

ROOT = Path(__file__).resolve().parents[2]
# Unused template of the theme; it holds links that lead nowhere.
LEFT_OUT_OF_SITE = ("_static/webpack-macros.html",)
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
SPECIAL_FORMS = (
    ("a note of one site program (`!!!`)", re.compile(r"^[ \t]*!!!")),
    ("a block of one site program (`:::`)", re.compile(r"^[ \t]*:::")),
    ("a code block whose language stands in braces", re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*\{")),
    ("a role in braces", re.compile(r"\{[A-Za-z][\w:+-]*\}\x00")),
    ("template brackets", re.compile(r"\{\{|\{%")),
)


class BuildError(Exception):
    """Why the site is refused."""


def run_steps(
    copy: Path, pages: list[dict], *, root: Path = ROOT, wheel: Path | None = None, stored: Path | None = None
) -> tuple[list[dict], dict[str, str]]:
    """Run the steps of the pages in `copy` and put their results into it; see `run_pages.run`."""
    try:
        return run_pages.run(root, copy, pages, wheel, stored)
    except run_pages.RunError as reason:
        raise BuildError(str(reason)) from reason


def find_wheel(folder: Path) -> Path:
    """The one wheel in `folder`."""
    found = sorted(folder.glob("*.whl"))
    if len(found) != 1:
        raise BuildError(f"{folder}: {len(found)} files *.whl, one is needed")
    return found[0]


def special_forms(text: str) -> list[str]:
    """The forms of one site program in a written page, with their line. Code is not looked into."""
    # Of a fenced block only its first line stays; the others are left empty, so the numbers hold.
    prose = re.sub(
        FENCE,
        lambda block: block[0].partition("\n")[0] + "\n" * block[0].count("\n"),
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    found = []
    for number, line in enumerate(prose.splitlines(), 1):
        plain = line if re.match(rf"[ \t]*{OPENER}", line) else CODE_SPAN.sub("\x00", line)
        found += [f"line {number}: {name}" for name, pattern in SPECIAL_FORMS if pattern.search(plain)]
    return found


def read_pages(docs: Path) -> list[dict]:
    """The listed pages; every page of `docs` is listed once, and every listed page is there.

    A row with `made: true` is the start of the made pages, which no file of `docs` holds.
    """
    listed = yaml.safe_load((docs / "pages.yaml").read_text(encoding="utf-8")) or []
    names = [page["page"] for page in listed]
    made = {page["page"] for page in listed if page.get("made")}
    found = {path.relative_to(docs).as_posix() for path in docs.rglob("*.md")}
    problems = [f"{name}: the page is in no menu; list it in pages.yaml" for name in sorted(found - set(names))]
    problems += [f"{name}: pages.yaml lists the page, and it is absent" for name in names if name not in found | made]
    problems += [f"{name}: the build makes this page; delete the file" for name in sorted(found & made)]
    problems += [
        f"{name}: pages.yaml: the made pages start at `{reference.INDEX_PAGE}`"
        for name in sorted(made - {reference.INDEX_PAGE})
    ]
    problems += [f"{name}: pages.yaml lists the page twice" for name in sorted(set(names)) if names.count(name) > 1]
    if not names:
        problems.append("the build has no pages: pages.yaml lists none")
    elif names[0] != "index.md":
        problems.append("pages.yaml: the first page is `index.md`, the start page")
    for name in sorted(found):
        problems += [f"{name}: {form}" for form in special_forms((docs / name).read_text(encoding="utf-8"))]
    if problems:
        raise BuildError("\n".join(problems))
    return listed


def address(name: str) -> str:
    """The address of a page below the root of the site."""
    stem = name.removesuffix(".md")
    if stem == "index":
        return ""
    return f"{stem.removesuffix('/index')}/"


def headings(text: str) -> list[str]:
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    return [
        " ".join(
            "".join(
                child.content for child in (tokens[i + 1].children or []) if child.type in ("text", "code_inline")
            ).split()
        )
        for i, token in enumerate(tokens)
        if token.type == "heading_open"
    ]


def choose(root: Path, pages: list[dict], version: str | None) -> release_pages.Choice:
    """The pages and passages that the site of `version` shows."""
    try:
        return release_pages.choose(root, pages, version)
    except release_pages.ChoiceError as reason:
        raise BuildError(str(reason)) from reason


def write_copy(docs: Path, copy: Path, choice: release_pages.Choice) -> None:
    """The chosen written pages without the marks of passages."""
    for name, text in choice.texts.items():
        target = copy / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(without_marks(text), encoding="utf-8")
    # Pictures and other files the pages show go along as they are.
    for path in docs.rglob("*"):
        if path.is_file() and path.suffix not in (".md", ".py", ".yaml", ".pyc"):
            target = copy / path.relative_to(docs)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def write_menus(copy: Path, pages: list[dict], made: list[reference.Made]) -> None:
    """The menus: the start page lists the pages of `pages.yaml`, and a made page those below it."""
    menus = {
        entry.page: [(title, posixpath.relpath(page, posixpath.dirname(entry.page))) for page, title in entry.children]
        for entry in made
    }
    menus["index.md"] = [(entry["title"], entry["page"]) for entry in pages[1:]]
    for name, entries in menus.items():
        if entries:
            lines = "\n".join(f"{title} <{page.removesuffix('.md')}>" for title, page in entries)
            with (copy / name).open("a", encoding="utf-8") as page:
                page.write(f"\n```{{toctree}}\n:hidden:\n\n{lines}\n```\n")


def sphinx(docs: Path, copy: Path, output: Path, doctrees: Path, version: str, commit: str | None) -> None:
    """Build the copy; `conf.py` reads the version and the commit from the environment."""
    facts = {"HYDRO_FETCH_DOCS_VERSION": version, "HYDRO_FETCH_DOCS_COMMIT": commit or "unknown"}
    done = subprocess.run(
        [
            *(sys.executable, "-m", "sphinx", "-b", "dirhtml", "-W", "--keep-going", "-q"),
            *("-c", str(docs), "-d", str(doctrees), str(copy), str(output)),
        ],
        capture_output=True,
        text=True,
        env=os.environ | facts,
    )
    if done.returncode:
        raise BuildError(f"Sphinx refused the pages:\n{done.stdout}{done.stderr}".rstrip())


def _commit(root: Path) -> str | None:
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    return None if done.returncode else done.stdout.strip()


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def write_evidence(
    root: Path,
    result: Path,
    choice: release_pages.Choice,
    version: str,
    commit: str | None,
    run: tuple[str, Path | None, list[dict], dict[str, str]],
    runs_by_hand: dict[str, dict],
) -> None:
    """Write `files.json`, every file of the site, and `record.json`, what the site was built from and shows.

    `run` is the mode of the run of the steps, its wheel, the record of each step and, for each page,
    where its results come from.
    """
    mode, wheel, records, origins = run
    site, lock = result / "site", root / "uv.lock"
    files = {
        path.relative_to(site).as_posix(): {"sha256": _sha256(path), "size": path.stat().st_size}
        for path in sorted(site.rglob("*"))
        if path.is_file()
    }
    record = {
        "version": version,
        "commit": commit,
        "python": platform.python_version(),
        "lock_digest": _sha256(lock) if lock.is_file() else None,
        "site_program": f"sphinx {site_program.__version__}",
        "wheel": _sha256(wheel) if wheel else None,
        "mode": mode,
        "left_out": [system.name for system in choice.left_out],
        "steps": records,
        "pages": origins,
        "by_hand": runs_by_hand,
    }
    for name, content in (("files.json", files), ("record.json", record)):
        (result / name).write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def check_by_hand(
    root: Path, sources: reference.Sources | None, choice: release_pages.Choice, version: str | None
) -> dict[str, dict]:
    """The state of each run by hand; refuse a step without one, and for a version an expired one."""
    try:
        runs = by_hand.check(root, sources)
    except by_hand.RefusedError as reason:
        raise BuildError(str(reason)) from reason
    expired = {
        page: f"{page}: the run by hand has expired: {', '.join(run['expired'])}"
        for page, run in runs.items()
        if run["expired"]
    }
    held = {row["page"] for row in choice.pages} | set(by_hand.OUTSIDE)
    if version is not None and (refused := [told for page, told in expired.items() if page in held]):
        raise BuildError("\n".join(refused))
    for told in expired.values():
        print(told)
    return runs


def build(
    root: Path = ROOT,
    sources: reference.Sources | None = None,
    version: str | None = None,
    result: Path | None = None,
    wheel: Path | None = None,
    steps: bool = True,
) -> Path:
    """Build and check the site of the pages in `root/docs`; return the folder of the finished site.

    `sources` is what the made pages are written from; without it, the package. `version` is the
    release the site is chosen for; without it, the site is the development copy. `result` is the
    folder that gets the site and its evidence, `root/build/docs` unless given. The steps of the
    pages are run with `wheel`, which pages with steps need; with `steps` false none is run.
    """
    docs, result = root / "docs", result or root / "build" / "docs"
    # A refused build leaves no site behind that could be taken for a passed one.
    shutil.rmtree(result, ignore_errors=True)
    choice = choose(root, read_pages(docs), version)
    runs_by_hand = check_by_hand(root, sources, choice, version)
    pages = choice.pages
    moved = yaml.safe_load((docs / "moved.yaml").read_text(encoding="utf-8")) or {}
    shown, commit = version or "dev", _commit(root)
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-docs-") as scratch:
        copy, site = Path(scratch) / "pages", Path(scratch) / "site"
        write_copy(docs, copy, choice)
        written = [page["page"] for page in pages if not page.get("made")]
        try:
            made = reference.write(copy, written, len(written) < len(pages), sources, choice.systems)
        except reference.RefusedError as reason:
            raise BuildError(str(reason)) from reason
        # The made pages stand where `pages.yaml` has their row, their start first.
        ordered = sorted(made, key=lambda entry: entry.page != reference.INDEX_PAGE)
        listed = []
        for page in pages:
            if page.get("made"):
                listed += [(entry.page, entry.entries) for entry in ordered]
            else:
                listed.append((page["page"], []))
        contents = {
            "pages": [
                {
                    "page": address(name),
                    "headings": headings((copy / name).read_text(encoding="utf-8")),
                    "entries": entries,
                }
                for name, entries in listed
            ]
        }
        if version is not None:
            # An old address whose page the version leaves out leads to its start page.
            addresses = {page["page"] for page in contents["pages"]}
            moved = {old: new if new in addresses else "" for old, new in moved.items()}
        contents["moved"] = moved
        if steps:
            stored = None if version is not None else Path(__file__).resolve().parent / "stored"
            mode = "change" if version is None else "release"
            records, origins = run_steps(copy, pages, root=root, wheel=wheel, stored=stored)
        else:
            mode, records, origins = "without-steps", [], {page["page"]: "none" for page in pages}
        # After the run, which reads the pages as they are written.
        write_menus(copy, pages, made)
        sphinx(docs, copy, site, Path(scratch) / "doctrees", shown, commit)
        for name in LEFT_OUT_OF_SITE:
            (site / name).unlink(missing_ok=True)
        shutil.rmtree(site / ".doctrees", ignore_errors=True)
        never_shown = kinds.read_table().get("never_shown", [])
        if problems := site_check.check(site, contents, moved, never_shown):
            raise BuildError("\n".join(problems))
        shutil.copytree(site, result / "site")
    (result / "contents.json").write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")
    write_evidence(root, result, choice, shown, commit, (mode, wheel, records, origins), runs_by_hand)
    return result / "site"


def report_release(root: Path = ROOT) -> None:
    """Build the choice for a release away from the site, and say what would break."""
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-release-") as scratch:
        try:
            build(root, version="release", result=Path(scratch) / "docs", steps=False)
        except BuildError as reason:
            print(f"a release would be refused; this stops no change:\n{reason}")
        else:
            print("the choice for a release builds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", help="the release to build the site of; a leading `v` is dropped")
    parser.add_argument("--report-release", action="store_true", help="only say what a release would break")
    parser.add_argument("--files", type=Path, metavar="DIR", help="the folder of the wheel that runs the steps")
    parser.add_argument("--without-steps", action="store_true", help="build without running or checking a step")
    args = parser.parse_args(argv)
    try:
        if args.report_release:
            report_release()
            return 0
        site = build(
            version=args.version.removeprefix("v") if args.version else None,
            wheel=find_wheel(args.files) if args.files else None,
            steps=not args.without_steps,
        )
    except (BuildError, tools.ToolError) as reason:
        print(f"the site is refused:\n{reason}", file=sys.stderr)
        return 1
    print(f"the site is in {site.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
