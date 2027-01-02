"""Choose the passages of the written pages that one version of the site shows.

The development copy shows all of them. A version shows a passage when its `system` and all its
`needs` are finished in `systems.toml`. A page without such a passage goes, with its row in the
menus. When only the passage of the title goes, the heading stays without its text. The page of
limits gets a closing part that names every unfinished system, and is the one page that does.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import passages
from markdown_it import MarkdownIt

from hydro_fetch.equivalence import register
from hydro_fetch.equivalence.range_cutter import CorpusError

START_PAGE = "index.md"
LIMITS_PAGE = "limits.md"


class ChoiceError(Exception):
    """Why a version cannot be chosen."""


@dataclass(frozen=True)
class Choice:
    """What one build shows."""

    # The rows of `pages.yaml` that stay.
    pages: list[dict]
    # Each written page that stays, with its chosen text and the marks of its passages.
    texts: dict[str, str]
    # Every system with its state; none for the development copy, which shows everything.
    systems: list[register.System] | None = None

    @property
    def left_out(self) -> list[register.System]:
        return [system for system in self.systems or () if not system.complete]


def _title(lines: list[str]) -> tuple[int, int] | None:
    """The first line of the title of a page and the line after it."""
    for token in MarkdownIt("commonmark").parse("\n".join(lines)):
        if token.type == "heading_open" and token.tag == "h1":
            return token.map[0], token.map[1]
    return None


def _chosen(name: str, text: str, names: Collection[str], finished: Collection[str]) -> tuple[str, bool]:
    """The text of a page with the passages of finished systems alone, and whether one stays."""
    text = text.replace("\r\n", "\n")
    found, problems = passages.read(name, text, names)
    if problems:
        raise ChoiceError("\n".join(problems))
    lines = text.split("\n")
    title = _title(lines)
    starts = [passage.line - 1 for passage in found]
    kept = lines[: starts[0]] if starts else list(lines)
    stays = False
    for passage, first, end in zip(found, starts, [*starts[1:], len(lines)], strict=True):
        if passage.system in finished and all(need in finished for need in passage.needs):
            kept += lines[first:end]
            stays = True
        elif title and title[0] == first:
            kept += [*lines[first : title[1]], ""]
    return "\n".join(kept), stays


def _not_in_this_version(text: str, left_out: list[register.System]) -> str:
    listed = "\n".join(f"- **{system.name}**: {system.sentence}" for system in left_out)
    return f"{text.rstrip()}\n\n## Not in this version\n\n{listed}\n"


def choose(root: Path, pages: list[dict], version: str | None) -> Choice:
    """What the site of `version` shows of the listed `pages` of `root`; without a version, everything."""
    docs = root / "docs"
    written = [page["page"] for page in pages if not page.get("made")]
    sources = {name: (docs / name).read_text(encoding="utf-8") for name in written}
    if version is None:
        return Choice(pages, sources)
    try:
        systems = register.system_records(root)
    except CorpusError as error:
        raise ChoiceError(str(error)) from error
    names = {system.name for system in systems}
    finished = {system.name for system in systems if system.complete}
    left_out = [system for system in systems if not system.complete]
    texts = {}
    for name, source in sources.items():
        text, stays = _chosen(name, source, names, finished)
        if name == START_PAGE and not stays:
            raise ChoiceError(f"{name}: version {version} would have no start page; none of its passages is finished")
        if name == LIMITS_PAGE and left_out:
            texts[name] = _not_in_this_version(text, left_out)
        elif stays:
            texts[name] = text
    return Choice([page for page in pages if page.get("made") or page["page"] in texts], texts, systems)
