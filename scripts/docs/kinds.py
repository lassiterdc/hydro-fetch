#!/usr/bin/env python3
"""Find all public text, sort it into the kinds of `kinds.yaml` and hand it to the checks.

Run as a program, this builds the site, sorts every candidate and prints each kind with the number
of texts read and each part left out. A check gets its texts from `texts(check)`, which reads the
finished site of the last build.

    uv run --locked --group docs --python 3.13 python scripts/docs/kinds.py

Status 0 means every candidate has its place; 1 that one has none, that a row of the list found
nothing without saying why it may, or that the site was refused.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TABLE = HERE / "kinds.yaml"
WAYS = {"files", "description", "entries", "commands", "pages", "site"}
KIND_KEYS = ("name", "owner", "source", "checks", "found")
LEFT_OUT_KEYS = ("name", "reason", "found")

# A candidate is (where it comes from, its name): a tracked file, the description of the package,
# an entry of the code or a file of the finished site.
Candidate = tuple[str, str]


class KindsError(Exception):
    """Why the texts cannot be handed out."""


@dataclass(frozen=True)
class Text:
    """One text of one kind: a file, or the words themselves."""

    kind: str
    name: str
    path: Path | None = None
    words: str | None = None

    def read(self) -> str:
        return self.words if self.words is not None else self.path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class Survey:
    """The list, what every row of it found, and what is wrong."""

    table: dict
    found: dict[str, list[Candidate]]  # name of a row to its candidates
    entries: dict[str, str]
    problems: list[str]

    def report(self) -> str:
        lines = ["kinds, with the number of texts read:"]
        lines += [f"  {row['name']}: {len(self.found[row['name']])}" for row in self.table["kinds"]]
        lines.append("left out:")
        lines += [
            f"  {row['name']}: {len(self.found[row['name']])} ({row['reason']})" for row in self.table["left_out"]
        ]
        return "\n".join(lines)


def _pattern(pattern: str) -> re.Pattern[str]:
    """`*` stays inside a folder and `**` crosses folders."""
    pieces = {"**/": "(?:[^/]*/)*", "**": ".*", "*": "[^/]*"}
    return re.compile("".join(pieces.get(part, re.escape(part)) for part in re.split(r"(\*\*/|\*\*|\*)", pattern)))


def _matching(names: Iterable[str], patterns: list[str]) -> list[str]:
    compiled = [_pattern(pattern) for pattern in patterns]
    return [name for name in names if any(pattern.fullmatch(name) for pattern in compiled)]


def read_table(path: Path = TABLE) -> dict:
    table = yaml.safe_load(path.read_text(encoding="utf-8"))
    problems, names = [], set()
    for part, keys in (("kinds", KIND_KEYS), ("left_out", LEFT_OUT_KEYS)):
        for row in table[part]:
            name = row.get("name")
            problems += [f"{path.name}: the row `{name}` has no `{key}`" for key in keys if not row.get(key)]
            problems += [f"{path.name}: `{name}`: no way `{way}`" for way in set(row.get("found") or ()) - WAYS]
            if name in names:
                problems.append(f"{path.name}: two rows are called `{name}`")
            names.add(name)
    if problems:
        raise KindsError("\n".join(problems))
    return table


def _tracked(root: Path) -> list[str]:
    done = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True)
    if done.returncode:
        raise KindsError(f"git ls-files: {done.stderr.strip()}")
    return [name for name in done.stdout.split("\0") if name]


def _code_entries() -> dict[str, str]:
    """Every entry of the code with its text; there is none before `reference.py` is."""
    if not (HERE / "reference.py").is_file():
        return {}
    import reference

    return dict(reference.entries())


def _site(root: Path) -> tuple[list[str], list[str], list[str]]:
    """Every file of the finished site, the pages of contents.json and those of them that are made."""
    result = root / "build" / "docs"
    site, contents = result / "site", result / "contents.json"
    if not contents.is_file():
        raise KindsError(f"there is no finished site in {result}; run scripts/docs/build.py first")
    files = sorted(path.relative_to(site).as_posix() for path in site.rglob("*") if path.is_file())
    pages = json.loads(contents.read_text(encoding="utf-8"))["pages"]
    listed = [f"{page['page']}index.html" for page in pages]
    made = [name for name, page in zip(listed, pages, strict=True) if page["entries"]]
    return files, listed, made


def survey(root: Path = ROOT, table: Path = TABLE, entries: Mapping[str, str] | None = None) -> Survey:
    """Sort every candidate of the repository in `root` and of its finished site into the list."""
    listed_table = read_table(table)
    rows = [*listed_table["kinds"], *listed_table["left_out"]]
    tracked = _tracked(root)
    site, listed, made = _site(root)
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    entries = dict(_code_entries() if entries is None else entries)
    # A command without an entry has an empty text, which the check of presence refuses.
    for command in project.get("scripts", {}):
        name = f"command:{command}"
        if not any(entry == name or entry.startswith(f"{name} ") for entry in entries):
            entries[name] = ""

    prose = set(_matching(tracked, listed_table["prose"]))
    prose.update(*(_matching(tracked, row["found"].get("files", [])) for row in rows))
    candidates: list[Candidate] = [("file", name) for name in sorted(prose)]
    if "description" in project:
        candidates.append(("description", "pyproject.toml: description"))
    candidates += [("entry", name) for name in entries]
    candidates += [("site", name) for name in site]

    def finds(found: dict) -> list[Candidate]:
        wanted: set[Candidate] = set()
        wanted.update(("file", name) for name in _matching(sorted(prose), found.get("files", [])))
        if found.get("description"):
            wanted.add(("description", "pyproject.toml: description"))
        starts = tuple(found.get("entries", ())) + (("command:",) if found.get("commands") else ())
        wanted.update(("entry", name) for name in entries if name.startswith(starts))
        if pages := found.get("pages"):
            wanted.update(("site", name) for name in {"listed": listed, "made": made}[pages])
        wanted.update(("site", name) for name in _matching(site, found.get("site", [])))
        return [candidate for candidate in candidates if candidate in wanted]

    found = {row["name"]: finds(row["found"]) for row in rows}
    of_a_kind = {candidate for row in listed_table["kinds"] for candidate in found[row["name"]]}
    left_out = {candidate for row in listed_table["left_out"] for candidate in found[row["name"]]}
    problems = [
        f"{name}: a text of no kind and not left out ({where})"
        for where, name in candidates
        if (where, name) not in of_a_kind | left_out
    ]
    problems += [f"{name}: of a kind and left out at once ({where})" for where, name in sorted(of_a_kind & left_out)]
    problems += [
        f"{row['name']}: finds nothing, and no `may_be_empty` says why"
        for row in rows
        if not found[row["name"]] and not row.get("may_be_empty")
    ]
    return Survey(listed_table, found, entries, problems)


def texts(check: str, root: Path = ROOT, table: Path = TABLE, entries: Mapping[str, str] | None = None) -> list[Text]:
    """The texts of every kind that `check` looks at."""
    result = survey(root, table, entries)
    kinds = [row for row in result.table["kinds"] if check in row["checks"]]
    if not kinds:
        raise KindsError(f"no kind is checked by `{check}`")

    def text(kind: str, where: str, name: str) -> Text:
        if where == "file":
            return Text(kind, name, path=root / name)
        if where == "site":
            return Text(kind, name, path=root / "build" / "docs" / "site" / name)
        if where == "entry":
            return Text(kind, name, words=result.entries[name])
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        return Text(kind, name, words=project["description"])

    return [text(row["name"], *candidate) for row in kinds for candidate in result.found[row["name"]]]


def main() -> int:
    import build  # needs the libraries of the site, which the checks that only ask for texts do not
    import tools

    try:
        build.build()
        result = survey()
    except (build.BuildError, tools.ToolError, KindsError) as reason:
        print(f"the texts cannot be sorted:\n{reason}", file=sys.stderr)
        return 1
    print(result.report())
    if result.problems:
        print("\n".join(result.problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
