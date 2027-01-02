#!/usr/bin/env python3
"""Keep the record of the steps that a person runs by hand, and say whether it still holds.

    by_hand.py record PAGE --by NAME --outcomes FILE

`PAGE` is a page as `docs/pages.yaml` names it, or `README.md` or `CONTRIBUTING.md`. FILE is YAML
with what was run and what came of each step of the page marked `by-hand`:

    version: 1.2.0                 # the version that was run
    image: sha256:...              # the digest of the image used
    steps:
      NAME: {outcome: successful, printed: "..."}     # or `failed`, or `not run`

`docs/by_hand.yaml` holds one record for each page: who, date, version, commit, the outcomes and
the state at that time. The state is the text of the steps, the example files, `uv.lock`, the
image recipe with the digest of the image, and what the passages of the page rely on, as
`review.py` fingerprints it. A confirmation in `docs/reviews.yaml` is no part of it.

Two questions are answered apart from each other. A step that no record lists as successful fails
every check. A record whose state is not that of now has expired: a change is told so, and a
version that holds the page is refused. `record` does not run on GitHub.

Status 0 means the record is written, 1 that it was refused.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import subprocess
import sys
from functools import cached_property
from pathlib import Path

import reference
import review as reviews
import steps
import yaml
from passages import without_marks

ROOT = Path(__file__).resolve().parents[2]
RECORDS = Path("docs", "by_hand.yaml")
# Pages outside `docs/`.
OUTSIDE = ("README.md", "CONTRIBUTING.md")
OUTCOMES = ("successful", "failed", "not run")
EXAMPLES = Path("docs", "examples")
LOCK = Path("uv.lock")
RECIPE = (Path("container", "Dockerfile"), Path("scripts", "build_image.py"))
HEADER = "# Written by scripts/docs/by_hand.py; its docstring says what a record holds.\n"


class RefusedError(Exception):
    """Why a record is not written, or why a check fails."""


def _file(page: str) -> str:
    """The path of a page below the root of the checkout."""
    return page if page in OUTSIDE else f"docs/{page}"


def named_steps(root: Path) -> dict[str, dict[str, str]]:
    """The code of each step run by hand, by page and name."""
    listed = root / "docs" / "pages.yaml"
    rows = (yaml.safe_load(listed.read_text(encoding="utf-8")) or []) if listed.is_file() else []
    found: dict[str, dict[str, str]] = {}
    problems = []
    for page in [*(row["page"] for row in rows if not row.get("made")), *OUTSIDE]:
        path = root / _file(page)
        if not path.is_file() or "by-hand" not in (text := path.read_text(encoding="utf-8")):
            continue
        # As the run reads it: a passage mark of several lines would part a mark from its block.
        text = without_marks(text)
        # No file is tracked here, so no script is started to check a checkout command.
        for block in steps.read(page, text, root, set()).blocks:
            if block.fate != "by-hand":
                continue
            if block.name in found.setdefault(page, {}):
                problems.append(f"{block.where}: the page has a step by hand `{block.name}` already")
            found[page][block.name] = block.code
    if problems:
        raise RefusedError("\n".join(problems))
    return {page: names for page, names in found.items() if names}


def records(root: Path) -> dict[str, dict]:
    """The records of `docs/by_hand.yaml`, by page."""
    path = root / RECORDS
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}


def _sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


class _Now:
    """The state of the checkout of `review`, as far as every page shares it."""

    def __init__(self, review: reviews.Review) -> None:
        self.review = review
        self.root = review.root

    @cached_property
    def shared(self) -> dict:
        examples = self.root / EXAMPLES
        return {
            "examples": {
                path.relative_to(examples).as_posix(): _sha256(path)
                for path in sorted(examples.rglob("*"))
                if path.is_file() and "__pycache__" not in path.parts
            },
            "lock": _sha256(self.root / LOCK),
            "recipe": {path.as_posix(): _sha256(self.root / path) for path in RECIPE},
        }

    def state(self, page: str, named: dict[str, str]) -> dict:
        """The state of one page, without the digest of the image, which only a run knows."""
        relied = sorted({thing for where, _, thing in self.review.pairs if where == _file(page)})
        things = self.review.things
        return {
            "steps": {name: reviews.fingerprint(code) for name, code in named.items()},
            **self.shared,
            "things": {
                name: reviews.fingerprint([things[name].parts, things[name].below]) if name in things else None
                for name in relied
            },
        }


def _changed(then: dict, now: dict) -> list[str]:
    """The parts of a recorded state that are not those of now."""
    found = []
    for part, value in now.items():
        before = then.get("image", {}).get("recipe") if part == "recipe" else then.get(part)
        if before == value:
            continue
        if isinstance(value, dict) and isinstance(before, dict):
            names = sorted(set(value) | set(before))
            found += [f"{part} {name}" for name in names if value.get(name) != before.get(name)]
        else:
            found.append(part)
    return found


def check(root: Path, sources: reference.Sources | None = None) -> dict[str, dict]:
    """Each page with steps by hand: who ran them, when, and what has changed since, under `expired`.

    A step that is not recorded as successful is refused.
    """
    named, stored = named_steps(root), records(root)
    problems = []
    for page, names in named.items():
        ran = stored.get(page, {}).get("steps", {})
        for name in names:
            outcome = ran.get(name, {}).get("outcome")
            if outcome != "successful":
                said = f"is recorded as `{outcome}`" if outcome else "has no run by hand"
                problems.append(f"{page}: the step `{name}` {said}; run it and record it with by_hand.py")
    if problems:
        raise RefusedError("\n".join(problems))
    if not named:
        return {}
    now = _Now(reviews.Review(sources or reference.Sources(root=root)))
    return {
        page: {key: str(stored[page][key]) for key in ("by", "date", "version", "commit")}
        | {"expired": _changed(stored[page]["state"], now.state(page, names))}
        for page, names in named.items()
    }


def _outcomes(path: Path, page: str, named: dict[str, str]) -> dict:
    """The file with the outcomes, which names every step of the page and no other."""
    try:
        given = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise RefusedError(f"{path}: {error}") from error
    if not isinstance(given, dict) or set(given) != {"version", "image", "steps"}:
        raise RefusedError(f"{path}: the file has `version`, `image` and `steps`")
    if not (given["version"] and given["image"] and isinstance(given["steps"], dict)):
        raise RefusedError(f"{path}: `version`, `image` and `steps` may not be empty")
    problems = [f"{page} has no step by hand `{name}`" for name in given["steps"] if name not in named]
    problems += [f"the step `{name}` of {page} is absent" for name in named if name not in given["steps"]]
    for name, step in given["steps"].items():
        if not isinstance(step, dict) or not set(step) <= {"outcome", "printed"} or step.get("outcome") not in OUTCOMES:
            problems.append(f"the step `{name}` has `outcome`, one of {', '.join(OUTCOMES)}, and may have `printed`")
    if problems:
        raise RefusedError("\n".join(f"{path}: {problem}" for problem in problems))
    return given


def record(page: str, by: str, outcomes: Path, review: reviews.Review) -> None:
    """Write the record of `page` into `docs/by_hand.yaml`, in place of the one it has."""
    if os.environ.get("GITHUB_ACTIONS"):
        raise RefusedError("no command that writes runs on GitHub")
    root = review.root
    named = named_steps(root)
    if page not in named:
        raise RefusedError(f"{page}: the page has no step by hand")
    given = _outcomes(outcomes, page, named[page])
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    if done.returncode:
        raise RefusedError(f"the commit cannot be read: {done.stderr.strip()}")
    state = _Now(review).state(page, named[page])
    state["image"] = {"recipe": state.pop("recipe"), "digest": str(given["image"])}
    stored = records(root)
    stored[page] = {
        "by": by,
        "date": datetime.date.today().isoformat(),
        "version": str(given["version"]),
        "commit": done.stdout.strip(),
        "steps": {
            name: {"outcome": step["outcome"], "printed": str(step.get("printed") or "")}
            for name, step in given["steps"].items()
        },
        "state": state,
    }
    path = root / RECORDS
    staged = path.with_name(path.name + ".tmp")
    staged.write_text(HEADER + yaml.safe_dump(dict(sorted(stored.items())), sort_keys=False), encoding="utf-8")
    staged.replace(path)


def main(argv: list[str] | None = None, review: reviews.Review | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("record")
    write.add_argument("page", metavar="PAGE")
    write.add_argument("--by", required=True, metavar="NAME", help="who ran the steps")
    write.add_argument("--outcomes", required=True, type=Path, metavar="FILE", help="what came of each step")
    args = parser.parse_args(argv)
    try:
        record(args.page, args.by, args.outcomes, review or reviews.Review())
    except RefusedError as reason:
        print(reason)
        return 1
    print(f"recorded {args.page} in {RECORDS.as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
