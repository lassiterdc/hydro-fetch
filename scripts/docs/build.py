#!/usr/bin/env python3
"""Build the documentation site and check it.

The written pages are copied to a temporary folder, the made pages of `reference.py` are written
beside them, the menus are written into the copy from `docs/pages.yaml`, the marks of passages
are taken out, Sphinx builds the copy and the finished folder is checked. It is handed on as
`build/docs/site/` with `build/docs/contents.json`.

    uv run --locked --group docs --python 3.13 python scripts/docs/build.py

Status 0 means the site is built and passed; 1 that it was refused.
"""

from __future__ import annotations

import json
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import kinds
import reference
import site_check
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


def choose(pages: list[dict]) -> list[dict]:
    """The pages and passages of this build: all of them."""
    return pages


def run_steps(_copy: Path) -> None:
    """Run the steps the pages hold: there are none that run."""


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


def write_copy(docs: Path, copy: Path, pages: list[dict]) -> None:
    """The written pages without the marks of passages."""
    for page in pages:
        if page.get("made"):
            continue
        text = (docs / page["page"]).read_text(encoding="utf-8")
        text = without_marks(text)
        target = copy / page["page"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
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


def sphinx(docs: Path, copy: Path, output: Path, doctrees: Path) -> None:
    done = subprocess.run(
        [
            *(sys.executable, "-m", "sphinx", "-b", "dirhtml", "-W", "--keep-going", "-q"),
            *("-c", str(docs), "-d", str(doctrees), str(copy), str(output)),
        ],
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise BuildError(f"Sphinx refused the pages:\n{done.stdout}{done.stderr}".rstrip())


def build(root: Path = ROOT, sources: reference.Sources | None = None) -> Path:
    """Build and check the site of the pages in `root/docs`; return the folder of the finished site.

    `sources` is what the made pages are written from; without it, the package.
    """
    docs, result = root / "docs", root / "build" / "docs"
    # A refused build leaves no site behind that could be taken for a passed one.
    shutil.rmtree(result, ignore_errors=True)
    pages = choose(read_pages(docs))
    moved = yaml.safe_load((docs / "moved.yaml").read_text(encoding="utf-8")) or {}
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-docs-") as scratch:
        copy, site = Path(scratch) / "pages", Path(scratch) / "site"
        write_copy(docs, copy, pages)
        written = [page["page"] for page in pages if not page.get("made")]
        try:
            made = reference.write(copy, written, len(written) < len(pages), sources)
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
        write_menus(copy, pages, made)
        run_steps(copy)
        sphinx(docs, copy, site, Path(scratch) / "doctrees")
        for name in LEFT_OUT_OF_SITE:
            (site / name).unlink(missing_ok=True)
        shutil.rmtree(site / ".doctrees", ignore_errors=True)
        never_shown = kinds.read_table().get("never_shown", [])
        if problems := site_check.check(site, contents, moved, never_shown):
            raise BuildError("\n".join(problems))
        shutil.copytree(site, result / "site")
    (result / "contents.json").write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")
    return result / "site"


def main() -> int:
    try:
        site = build()
    except (BuildError, tools.ToolError) as reason:
        print(f"the site is refused:\n{reason}", file=sys.stderr)
        return 1
    print(f"the site is in {site.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
