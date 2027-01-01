"""Read the passages of the written pages and their marks.

A passage is a heading with its text up to the next heading, whatever the level; text before the
first heading is a passage too. Each begins with a mark, an HTML comment that readers do not see:

    <!-- passage: deliver-rainfall
    system: delivery
    needs: [product]
    relies: [function:hydro_fetch.delivery.deliver.deliver]
    -->

`needs` may be left out. A passage that relies on no entry says `relies: nothing` with
`because: TEXT`. The mark stands directly under the heading, or at the top of the page.

This module is the one reader of marks. It uses the standard library and PyYAML only, so the
release check can use it as well.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import yaml

# A line that opens a fenced block. With a backtick after three backticks it is inline code instead.
OPENER = r"(?:`{3,}(?![^`\n]*`)|~{3,})"
FENCE = rf"^[ \t]*(?P<fence>{OPENER})[^\n]*(?:\n(?:.*?^[ \t]*(?P=fence)[`~]*[ \t]*$|.*\Z)|\Z)"
# A line that ends the block before it: a blank one, a heading or its underline, a comment or a fence.
_BREAK = rf"[ \t]*$| {{0,3}}(?:#{{1,6}}(?:[ \t]|$)|(?:=+|-+)[ \t]*$)|[ \t]*(?:<!--|{OPENER})"
# A span of inline code, which does not reach past the end of its block.
_SPAN = rf"(?<!`)(?P<ticks>`+)(?!`)(?:(?!\n(?:{_BREAK})).)+?(?<!`)(?P=ticks)(?!`)"
# Group `code` is what stays: code and other comments. A match without it is a mark.
FENCE_OR_MARK = re.compile(
    rf"(?P<code>{FENCE}|{_SPAN}|<!--(?!\s*passage:).*?-->)|<!--\s*passage:.*?-->", re.MULTILINE | re.DOTALL
)
_MARK = re.compile(r"<!--\s*passage:[ \t]*(?P<name>[^\n]*?)[ \t]*(?:\n(?P<body>.*?))?-->", re.DOTALL)
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
# A line of running text, which an underline makes a heading.
_PARAGRAPH = re.compile(r" {0,3}(?![-*+>|#][ \t]|\d+[.)][ \t]|\|)\S")
_KEYS = ("system", "needs", "relies", "because")


@dataclass(frozen=True)
class Passage:
    """One marked passage of a page."""

    page: str
    line: int
    name: str
    system: str
    needs: tuple[str, ...]
    # The entries it relies on; none when it says `nothing`, with the reason in `because`.
    relies: tuple[str, ...]
    because: str | None
    # The heading and the text, without the mark.
    text: str


def without_marks(text: str) -> str:
    """The text of a page as readers see it: without the marks. Every line keeps its number."""
    return FENCE_OR_MARK.sub(lambda match: match["code"] or "\n" * match[0].count("\n"), text)


def _blank(match: re.Match[str]) -> str:
    """Code and comments as filler of the same lines, so that nothing in them is read as a heading."""
    filler = "x" if match[0].startswith("`") and not match["fence"] else " "
    return re.sub(r"[^\n]", filler, match[0])


def _headings(lines: list[str]) -> list[tuple[int, int]]:
    """The first and the last line of each heading."""
    found = []
    for number, line in enumerate(lines):
        if _HEADING.match(line):
            found.append((number, number))
        elif number and _UNDERLINE.match(line) and _PARAGRAPH.match(lines[number - 1]):
            first = number - 1
            while first and _PARAGRAPH.match(lines[first - 1]):
                first -= 1
            found.append((first, number))
    return found


def _strings(value: object) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(isinstance(item, str) and item for item in value):
        return tuple(value)
    return None


def _passage(
    page: str, line: int, text: str, mark: str, systems: Collection[str] | None
) -> tuple[Passage | None, list[str]]:
    where = f"{page}:{line}"
    found = _MARK.fullmatch(mark)
    if found is None or not _NAME.fullmatch(found["name"]):
        return None, [f"{where}: the mark has no name of small letters, digits and hyphens after `passage:`"]
    try:
        body = yaml.safe_load(found["body"] or "") or {}
    except yaml.YAMLError as error:
        return None, [f"{where}: the mark cannot be read as YAML: {error}"]
    if not isinstance(body, dict):
        return None, [f"{where}: the mark is not a mapping"]
    problems = [f"unknown key `{key}`" for key in body if key not in _KEYS]
    system = body.get("system")
    if not isinstance(system, str) or not system:
        problems.append("`system` is absent")
        system = ""
    needs = _strings(body.get("needs", []))
    if needs is None:
        problems.append("`needs` is not a list of systems")
        needs = ()
    if systems is not None:
        problems += [f"there is no system `{name}`" for name in (system, *needs) if name and name not in systems]
    relies, because = body.get("relies"), body.get("because")
    if relies == "nothing":
        relies = ()
        if not isinstance(because, str) or not because.strip():
            problems.append("`relies: nothing` needs a reason under `because`")
    else:
        relies = _strings(relies)
        if not relies:
            problems.append("`relies` is neither a list of entries nor `nothing`")
        if because is not None:
            problems.append("`because` stands only with `relies: nothing`")
    if problems:
        return None, [f"{where}: {problem}" for problem in problems]
    return Passage(page, line, found["name"], system, needs, relies, because, text), []


def read(page: str, text: str, systems: Collection[str] | None = None) -> tuple[list[Passage], list[str]]:
    """The passages of one page and what is wrong with their marks."""
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    headings = _headings(FENCE_OR_MARK.sub(_blank, text).split("\n"))
    marks = [match for match in FENCE_OR_MARK.finditer(text) if match["code"] is None]
    # Each passage as its first line, the offset at which its mark belongs, and its end.
    parts = [(first, offsets[last + 1]) for first, last in headings]
    if not headings or headings[0][0]:
        top = offsets[headings[0][0]] if headings else len(text)
        if re.sub(r"<!--(?!\s*passage:).*?-->", "", text[:top], flags=re.DOTALL).strip():
            parts.insert(0, (0, 0))
    ends = [offsets[first] for first, _ in parts[1:]] + [len(text)]
    passages: list[Passage] = []
    problems: list[str] = []
    names: set[str] = set()
    for (first, after), end in zip(parts, ends, strict=True):
        where = f"{page}:{first + 1}"
        own = [match for match in marks if offsets[first] <= match.start() < end]
        if not own:
            problems.append(f"{where}: the passage has no mark")
            continue
        mark = own[0]
        if text[after : mark.start()].strip():
            problems.append(f"{where}: the mark does not stand directly under its heading")
        problems += [f"{page}:{text.count(chr(10), 0, extra.start()) + 1}: a second mark" for extra in own[1:]]
        body = (text[offsets[first] : mark.start()] + text[mark.end() : end]).strip()
        passage, wrong = _passage(page, first + 1, body, mark[0], systems)
        problems += wrong
        if passage is None:
            continue
        if passage.name in names:
            problems.append(f"{where}: the page has a passage `{passage.name}` already")
        names.add(passage.name)
        passages.append(passage)
    return passages, problems


def page_files(root: Path) -> list[Path]:
    """The written pages: the README, the file for contributors and the guide."""
    found = [root / name for name in ("README.md", "CONTRIBUTING.md")]
    return [path for path in found if path.is_file()] + sorted((root / "docs").rglob("*.md"))


def read_all(root: Path, systems: Collection[str] | None = None) -> tuple[list[Passage], list[str]]:
    """The passages of every written page of the repository at `root`."""
    passages: list[Passage] = []
    problems: list[str] = []
    for path in page_files(root):
        found, wrong = read(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"), systems)
        passages += found
        problems += wrong
    if not passages:
        problems.append("no passage was read")
    return passages, problems
