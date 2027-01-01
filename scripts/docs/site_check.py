"""Check a finished site, whatever program built it.

The site is a folder of HTML files in which a page is a folder with an `index.html`. `contents.json`
lists what it has to hold:

    {"pages": [{"page": "usage/", "headings": ["Usage"], "entries": []}]}

`page` is the address below the root, empty for the start page, `headings` are the texts of the
headings the source has, and `entries` are the ids a made page has to carry. `moved.yaml` gives for
each address of the site of before the address that takes its place.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

import tools
from bs4 import BeautifulSoup

# What a site program writes into a page where it could not make what was asked.
ERROR_MARKS = ".system-message, .problematic"
# GitHub takes the names of the owner and the repository in any case.
OWN_CODE = re.compile(r"^/(?i:lassiterdc/hydro-fetch)/(?:blob|blame|tree|raw|edit)/([^/]+)")
RAW_CODE = re.compile(r"^/(?i:lassiterdc/hydro-fetch)/(?:refs/(?:heads|tags)/)?([^/]+)")
VERSION_TAG = re.compile(r"v\d+(\.\d+)*((a|b|rc)\d+)?")


def _branch_of_own_code(link: str) -> str | None:
    """The name a link to our own code uses, if it is not a version tag."""
    parts = urlsplit(link)
    pattern = {"github.com": OWN_CODE, "www.github.com": OWN_CODE, "raw.githubusercontent.com": RAW_CODE}.get(
        parts.netloc.lower()
    )
    match = pattern.match(parts.path) if pattern else None
    return match[1] if match and not VERSION_TAG.fullmatch(match[1]) else None


def _heading_text(heading) -> str:
    for anchor in heading.select("a.headerlink"):
        anchor.decompose()
    return " ".join(heading.get_text().split())


def _page_problems(site: Path, entry: dict) -> list[str]:
    name = entry["page"] or "(start page)"
    file = site / entry["page"] / "index.html"
    if not file.is_file():
        return [f"{name}: the page is absent from the finished site"]
    soup = BeautifulSoup(file.read_text(encoding="utf-8"), "html.parser")
    problems = [f"{name}: the page holds an error: {mark.get_text()[:80]}" for mark in soup.select(ERROR_MARKS)]
    headings = {_heading_text(heading) for heading in soup.find_all(re.compile(r"h[1-6]"))}
    ids = {tag["id"] for tag in soup.find_all(id=True)}
    problems += [f"{name}: the heading `{text}` is absent" for text in entry["headings"] if text not in headings]
    problems += [f"{name}: the entry `{wanted}` is absent" for wanted in entry["entries"] if wanted not in ids]
    return problems


def _link_problems(site: Path) -> list[str]:
    problems = []
    for file in sorted(site.rglob("*.html")):
        soup = BeautifulSoup(file.read_text(encoding="utf-8"), "html.parser")
        for tag in soup.find_all(["a", "img"]):
            link = tag.get("href") or tag.get("src") or ""
            if branch := _branch_of_own_code(link):
                where = file.relative_to(site).as_posix()
                problems.append(f"{where}: {link}: a link to our code names `{branch}`, not a version tag")
    return problems


def _lychee_problems(site: Path) -> list[str]:
    """Every link inside the folder, headings and pictures included, without the network."""
    done = subprocess.run(
        [
            str(tools.program("lychee")),
            "--offline",
            "--include-fragments=anchor-only",
            "--index-files",
            "index.html",
            "--no-progress",
            "--root-dir",
            str(site),
            str(site),
        ],
        cwd=site.parent,
        capture_output=True,
        text=True,
    )
    return [] if done.returncode == 0 else [f"links:\n{done.stdout}{done.stderr}".rstrip()]


def _never_shown_problems(site: Path, words: Sequence[str]) -> list[str]:
    """The words that no file of the site holds, the index of its search included."""
    problems = []
    for file in sorted(site.rglob("*")):
        if file.is_file():
            content = file.read_bytes().lower()
            problems += [
                f"{file.relative_to(site).as_posix()}: `{word}` is never shown"
                for word in words
                if word.lower().encode() in content
            ]
    return problems


def check(site: Path, contents: dict, moved: dict[str, str], never_shown: Sequence[str] = ()) -> list[str]:
    """What is wrong with the finished site in `site`; nothing if it holds what it has to."""
    if not contents["pages"]:
        return ["the build has no pages"]
    problems = [problem for entry in contents["pages"] for problem in _page_problems(site, entry)]
    problems += [
        f"moved.yaml: `{old}`: its new place `{new}` is absent"
        for old, new in moved.items()
        if not (site / new / "index.html").is_file()
    ]
    problems += _never_shown_problems(site, never_shown) + _link_problems(site)
    return problems + _lychee_problems(site.resolve())
