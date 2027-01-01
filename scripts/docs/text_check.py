#!/usr/bin/env python3
"""Check the words of the public text.

Vale reads the written texts, where a finding names file and line, and then the finished site,
where the parts of the theme are taken out and each made entry of a page is read on its own, so
that a finding names the entry of the code. Docstrings that are shown are read by Griffe for the
form of their sections. `docs/exceptions.yaml` holds the findings that stand.

    uv run --locked --group docs --python 3.13 python scripts/docs/text_check.py

It reads the finished site of the last build. Status 0 means the text passed; 1 that it did not,
or could not be checked.
"""

from __future__ import annotations

import inspect
import json
import logging
import re
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import build
import kinds
import tools
import yaml
from bs4 import BeautifulSoup, Comment
from griffe import Docstring, DocstringSectionKind, parse_google

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / ".vale.ini"
EXCEPTION_KEYS = ("rule", "place", "text", "matches", "reason")
# A comment that switches Vale off, or one of its rules, gives no reason.
SWITCH = re.compile(r"<!--\s*vale\b", re.IGNORECASE)
# Words that the spelling rule finds. They are planted at both ends of each article.
MARKS = ("qzmarkstart", "qzmarkend")
# Headers that Griffe turns into a section when the form is right.
GOOGLE_HEADER = re.compile(
    r"^[ \t]*(Args|Arguments|Params|Parameters|Keyword Args|Keyword Arguments|Other Parameters|Returns|Yields|"
    r"Receives|Raises|Warns|Attributes|Functions|Methods|Classes|Modules|Examples?|Notes?|Warnings?):[ \t]*$",
    re.MULTILINE,
)
NUMPY_HEADER = re.compile(
    r"^[ \t]*(Parameters|Other Parameters|Returns|Yields|Receives|Raises|Warns|Attributes|Methods|Examples|Notes|"
    r"See Also|References)[ \t]*\n[ \t]*-{3,}[ \t]*$",
    re.MULTILINE,
)
REST_FIELD = re.compile(
    r"^[ \t]*(:(?:param|parameter|arg|argument|type|keyword|kwarg|returns?|rtype|raises?|yields?|var|ivar|cvar)\b"
    r"[^:\n]*:)",
    re.MULTILINE,
)


class TextError(Exception):
    """Why the text cannot be checked."""


@dataclass(frozen=True)
class Finding:
    rule: str
    place: str
    match: str
    message: str
    line: int | None = None
    level: str = "error"

    def __str__(self) -> str:
        where = self.place if self.line is None else f"{self.place}:{self.line}"
        return f"{where}: {self.rule}: {self.message}"


def run_vale(files: Mapping[str, str]) -> dict[str, list[dict]]:
    """The alerts of Vale for texts given as file name to content."""
    if not files:
        return {}
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-vale-") as scratch:
        for name, content in files.items():
            (Path(scratch) / name).write_text(content, encoding="utf-8")
        done = subprocess.run(
            [str(tools.program("vale")), "--config", str(CONFIG), "--no-global", "--output=JSON", *files],
            cwd=scratch,
            capture_output=True,
            text=True,
        )
    # 1 means that there are errors among the alerts; anything else that Vale did not run.
    if done.returncode not in (0, 1):
        raise TextError(f"Vale did not run:\n{done.stdout}{done.stderr}".rstrip())
    return json.loads(done.stdout)


def _finding(alert: dict, place: str, line: int | None) -> Finding:
    return Finding(alert["Check"], place, alert["Match"], alert["Message"], line, alert["Severity"])


def switches(name: str, text: str) -> list[str]:
    """The comments of a written text that switch Vale off; code is not looked into."""
    prose = re.sub(build.FENCE, lambda block: "\n" * block[0].count("\n"), text, flags=re.MULTILINE | re.DOTALL)
    prose = build.CODE_SPAN.sub("", prose)
    return [
        f"{name}: a comment switches Vale off; give the reason in docs/exceptions.yaml" for _ in SWITCH.finditer(prose)
    ]


def check_written(texts: list[kinds.Text]) -> tuple[list[Finding], list[str]]:
    """Read files and words as they are written; a finding names the text and its line."""
    files, names, problems = {}, {}, []
    for number, text in enumerate(texts):
        content = text.read()
        problems += switches(text.name, content)
        if text.name.startswith("function:"):
            # Vale would take the indented lines of a section for code and leave them out.
            content = "\n".join(line.lstrip() for line in content.splitlines())
        markdown = text.path is None or text.path.suffix == ".md"
        file = f"{number}{'.md' if markdown else '.txt'}"
        files[file], names[file] = content, text.name
    findings = [
        _finding(alert, names[file], alert["Line"]) for file, alerts in run_vale(files).items() for alert in alerts
    ]
    return findings, problems


def check_finished(
    pages: Mapping[str, Path], entries: Mapping[str, list[str]], table: dict
) -> tuple[list[Finding], list[str]]:
    """Read the finished pages without the parts of the theme.

    `pages` maps the name of each page to its file, `entries` the names of the made pages to the
    ids of their entries. `table` gives `theme_parts`, the selectors of what is taken out, and
    `article`, the selector of the text of a page.
    """
    files, places, marked, problems = {}, {}, [], []
    unused = {*table["theme_parts"], table["article"]}

    for number, (name, path) in enumerate(pages.items()):
        soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        # A comment of a written page is passed on into the site, where Vale would follow it.
        for comment in soup.find_all(string=lambda string: isinstance(string, Comment)):
            comment.extract()
        articles = soup.select(table["article"])
        if articles:
            unused.discard(table["article"])
        for article in articles:
            for position, mark in zip((0, len(article.contents) + 1), MARKS, strict=True):
                planted = soup.new_tag("p")
                planted.string = mark
                article.insert(position, planted)
        for selector in table["theme_parts"]:
            for part in soup.select(selector):
                unused.discard(selector)
                part.extract()
        parts = []
        for entry in entries.get(name, []):
            element = soup.find(id=entry)
            if element is None:
                problems.append(f"{name}: the entry `{entry}` is absent")
                continue
            # An empty anchor stands for the section that holds it.
            parts.append((entry, element if element.get_text(strip=True) else element.parent))
        # From the last to the first, so that an entry inside another is taken out before it.
        for index, (entry, element) in reversed(list(enumerate(parts))):
            file = f"{number}-{index}.html"
            files[file] = f"<html><body>{element.extract()}</body></html>"
            places[file] = f"{name} {entry}"
        file = f"{number}.html"
        files[file], places[file] = str(soup), name
        if articles:
            marked.append((number, name))

    findings, seen = [], set()
    for file, alerts in run_vale(files).items():
        for alert in alerts:
            if alert["Match"] in MARKS:
                seen.add((file.removesuffix(".html"), alert["Match"]))
            else:
                findings.append(_finding(alert, places[file], None))
    problems += [
        f"{name}: the mark `{mark}` of its article did not come out: Vale does not read the whole article"
        for number, name in marked
        for mark in MARKS
        if (str(number), mark) not in seen
    ]
    problems += [f"kinds.yaml: the selector `{selector}` matches nothing" for selector in sorted(unused)]
    return findings, problems


class _Warnings(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def docstring_findings(name: str, words: str) -> list[Finding]:
    """What is wrong with the sections of one docstring in the Google form."""
    # A fenced block is an example: its lines are no headers of the docstring. A word in its place,
    # at its indentation, keeps a section that holds nothing else.
    cleaned = re.sub(
        build.FENCE,
        lambda block: re.match(r"[ \t]*", block[0])[0] + "code",
        inspect.cleandoc(words),
        flags=re.MULTILINE | re.DOTALL,
    )
    logger, warnings = logging.getLogger("griffe"), _Warnings()
    logger.addHandler(warnings)
    try:
        # The words come without their function, so its names and types cannot be compared.
        sections = parse_google(Docstring(cleaned), warn_unknown_params=False, warn_missing_types=False)
    finally:
        logger.removeHandler(warnings)

    def finding(match: str, what: str) -> Finding:
        return Finding("Docstring", name, match, f"{what}: {match}")

    found = [finding(message, "Griffe") for message in warnings.messages]
    for section in sections:
        if section.kind is DocstringSectionKind.text:
            found += [
                finding(match[1], "a section the page does not show as one")
                for match in GOOGLE_HEADER.finditer(section.value)
            ]
    found += [finding(match[1], "a section of the NumPy form") for match in NUMPY_HEADER.finditer(cleaned)]
    found += [finding(match[1], "a field of the reStructuredText form") for match in REST_FIELD.finditer(cleaned)]
    return found


def read_exceptions(path: Path) -> list[dict]:
    rows = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    problems = []
    for number, row in enumerate(rows, 1):
        problems += [f"{path.name}: row {number} has no `{key}`" for key in EXCEPTION_KEYS if not row.get(key)]
        problems += [f"{path.name}: row {number}: no key `{key}`" for key in set(row) - set(EXCEPTION_KEYS)]
    if problems:
        raise TextError("\n".join(problems))
    return rows


def apply_exceptions(findings: list[Finding], rows: list[dict]) -> tuple[list[Finding], list[str]]:
    """The findings no row excuses, and the rows that do not match as often as they say."""
    found = Counter((finding.rule, finding.place, finding.match) for finding in findings)
    excused, problems = set(), []
    for row in rows:
        key = (row["rule"], row["place"], row["text"])
        if found[key] == row["matches"]:
            excused.add(key)
        else:
            problems.append(
                f"exceptions.yaml: {row['rule']} in {row['place']}: `{row['text']}` matches {found[key]} times, "
                f"not {row['matches']}"
            )
    return [f for f in findings if (f.rule, f.place, f.match) not in excused], problems


def check(root: Path = ROOT, table: Path = kinds.TABLE) -> tuple[list[Finding], list[str], str]:
    """The findings that stand, what else is wrong, and what was read."""
    site = root / "build" / "docs" / "site"
    texts = kinds.texts("vale", root, table)
    # A page of two kinds is read once.
    pages = {t.name: t.path for t in texts if t.path and t.path.is_relative_to(site)}
    written = [t for t in texts if t.name not in pages]
    contents = json.loads((site.parent / "contents.json").read_text(encoding="utf-8"))
    entries = {f"{page['page']}index.html": page["entries"] for page in contents["pages"] if page["entries"]}
    docstrings = kinds.texts("griffe", root, table)

    findings, problems = check_written(written)
    finished, more = check_finished(pages, entries, kinds.read_table(table))
    findings += finished
    problems += more
    for text in docstrings:
        findings += docstring_findings(text.name, text.read())
    findings, more = apply_exceptions(findings, read_exceptions(root / "docs" / "exceptions.yaml"))
    read = f"read: {len(written)} written texts, {len(pages)} finished pages, {len(docstrings)} docstrings"
    return findings, problems + more, read


def main() -> int:
    try:
        findings, problems, read = check()
    except (TextError, kinds.KindsError, tools.ToolError) as reason:
        print(f"the text cannot be checked:\n{reason}", file=sys.stderr)
        return 1
    print(read)
    advice = [f for f in findings if f.level != "error"]
    for finding in advice:
        print(f"advice: {finding}")
    print(f"{len(advice)} pieces of advice; they stop nothing")
    problems = [str(f) for f in findings if f.level == "error"] + problems
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
