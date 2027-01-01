#!/usr/bin/env python3
"""Compare the written pages with what they rely on, and keep what was looked at.

    review.py show [PAGE[#PASSAGE]]                      what waits for a look
    review.py confirm PAGE#PASSAGE THING ...             one pair of passage and thing
    review.py decide FUNCTION... ...                     a change further down
    review.py agree PAGE ...                             a whole page
    review.py check                                      every pair and every page
    review.py report [--last N]                          what the last changes asked for

A passage names what it relies on in its mark (`passages.py`). `docs/reviews.yaml` holds four
blocks. `confirmations` has one row for each pair of passage and thing, with the fingerprint of
the passage and, apart from each other, those of what the thing is. `below` has one line for each
function further down, with the fingerprint last accepted, and `decisions` what was decided about a
change of one. `agreements` has one row for each written page.

Every row names who made the change and the documentation editor, who have to differ. None of the
commands that write runs on GitHub.

Status 0 means success, 1 that the check failed or a command was refused.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

import passages
import reference
import uses
import yaml

REVIEWS = Path("docs", "reviews.yaml")
STATEMENTS = Path("docs", "statements.yaml")
SYSTEMS = Path("tests", "equivalence", "register", "systems.toml")
BLOCKS = {"confirmations": list, "below": dict, "decisions": list, "agreements": list}
PARTS = ("text", "allowed", "default", "value_version")
LIMITS = (
    "A passage that forgets to name something is not found, and all agents commit under one name, "
    "so two names are not proven to be two people."
)
HEADER = "# Written by scripts/docs/review.py; its docstring says what each block holds.\n"


class RefusedError(Exception):
    """Why a command does not write."""


class Thing(NamedTuple):
    """What a passage relies on, as it is now: the fingerprints and the functions further down."""

    parts: dict
    below: dict[str, str]
    entry: reference.Entry | None


# A pair of passage and thing: page, name of the passage, name of the thing.
Pair = tuple[str, str, str]


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _pair(row: dict) -> Pair:
    return row["passage"]["page"], row["passage"]["name"], row["thing"]


def _shown(pair: Pair) -> str:
    return f"{pair[0]}#{pair[1]} relying on {pair[2]}"


def _load(text: str) -> dict:
    loaded = yaml.safe_load(text) or {}
    return {name: loaded.get(name) or kind() for name, kind in BLOCKS.items()}


class _Uses(uses.Uses):
    """`uses.Uses` that takes the digest of a function once, however many passages stand above it."""

    def __init__(self, sources: reference.Sources) -> None:
        super().__init__(sources)
        self._digests: dict[str, str] = {}

    def _unit_digest(self, name: str) -> str:
        if name not in self._digests:
            self._digests[name] = super()._unit_digest(name)
        return self._digests[name]


class Review:
    """The pages, the code and the stored rows of the repository of `sources`."""

    def __init__(self, sources: reference.Sources | None = None, systems: dict[str, bool] | None = None) -> None:
        self.sources = sources or reference._of_package()
        self.root = self.sources.root
        if systems is None:
            listed = tomllib.loads((self.root / SYSTEMS).read_text(encoding="utf-8"))["system"]
            systems = {row["name"]: row["complete"] for row in listed}
        self.systems = systems
        self.passages, self.mark_problems = passages.read_all(self.root, set(systems))
        self.pairs: dict[Pair, passages.Passage] = {
            (one.page, one.name, thing): one for one in self.passages for thing in one.relies
        }
        path = self.root / REVIEWS
        self.rows = _load(path.read_text(encoding="utf-8") if path.is_file() else "")

    @cached_property
    def uses(self) -> uses.Uses:
        return _Uses(self.sources)

    @cached_property
    def entries(self) -> dict[str, reference.Entry]:
        return reference.collect(self.sources)[0]

    @cached_property
    def things(self) -> dict[str, Thing]:
        """Every thing a passage relies on. One that is absent is left out; `uses.check` names it."""
        found = {}
        for name in sorted({thing for _, _, thing in self.pairs}):
            kind, _, path = name.partition(":")
            entry, roots = None, []
            if kind in ("script", "file"):
                if not (self.root / path).is_file():
                    continue
                answer = reference.now(name, self.sources)
                if kind == "script":
                    roots = [reference.Root(path, (self.root / path).read_text(encoding="utf-8"))]
            elif entry := self.entries.get(name):
                answer = {part: getattr(entry, part) for part in PARTS}
                roots = entry.roots
            else:
                continue
            followed = self.uses.follow(roots)
            parts = {part: fingerprint(answer[part]) for part in PARTS}
            parts |= {"code": followed.code, "uses": followed.uses}
            found[name] = Thing(parts, followed.below, entry)
        return found

    def changed(self, row: dict, pair: Pair) -> list[str]:
        """The parts of a confirmed pair that are not what they were."""
        found = [] if row["passage_is"] == fingerprint(self.pairs[pair].text) else ["passage"]
        now, then = self.things[pair[2]].parts, row["thing_is"]
        found += [part for part in PARTS if now[part] != then[part]]
        for group in ("code", "uses"):
            found += [
                f"{group} {name}"
                for name in sorted(set(now[group]) | set(then[group]))
                if now[group].get(name) != then[group].get(name)
            ]
        return found

    def waiting(self) -> Iterator[tuple[Pair, str]]:
        """The pairs that need a confirmation, each with the reason."""
        confirmed = {_pair(row): row for row in self.rows["confirmations"]}
        opened = {tuple(pair) for decision in self.rows["decisions"] for pair in decision["open"]}
        for pair in self.pairs:
            if pair[2] not in self.things:
                continue
            if pair not in confirmed:
                yield pair, "not confirmed"
            elif parts := self.changed(confirmed[pair], pair):
                yield pair, "changed: " + ", ".join(parts)
            elif pair in opened:
                yield pair, "open: a function further down behaves differently"

    def above(self) -> dict[str, list[Pair]]:
        """Each function further down with the pairs above it."""
        found: dict[str, list[Pair]] = {}
        for pair in self.pairs:
            if thing := self.things.get(pair[2]):
                for name in thing.below:
                    found.setdefault(name, []).append(pair)
        return found

    def moved(self) -> dict[str, tuple[str | None, str]]:
        """The functions further down that are not as last accepted, with both fingerprints."""
        now = {name: digest for thing in self.things.values() for name, digest in thing.below.items()}
        accepted = self.rows["below"]
        return {name: (accepted.get(name), digest) for name, digest in now.items() if accepted.get(name) != digest}

    # The check.

    def _named(self) -> list[str]:
        """Supported datasets, options and commands that no passage names."""
        wanted = [
            name
            for name, entry in self.entries.items()
            if name.startswith(("dataset:", "option:")) and entry.allowed == "supported"
        ]
        pending = [(f"command:{name}", command.parser()) for name, command in self.sources.commands.items()]
        while pending:
            name, parser = pending.pop()
            wanted.append(name)
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    pending += [(f"{name} {word}", inner) for word, inner in action.choices.items()]
        named = {thing for _, _, thing in self.pairs}
        return [f"{name}: no passage names it" for name in wanted if name not in named]

    def _statements(self) -> tuple[list[str], list[str]]:
        """What is wrong with the list of statements, and the statements not yet asked for."""
        path = self.root / STATEMENTS
        rows = (yaml.safe_load(path.read_text(encoding="utf-8")) or []) if path.is_file() else []
        written = {(one.page, one.name) for one in self.passages}
        problems, reports = [], []
        for row in rows:
            said = row.get("said_by")
            if (
                set(row) - {"system", "statement", "said_by"}
                or not row.get("statement")
                or row.get("system") not in self.systems
                or (said is not None and set(said) != {"page", "passage"})
            ):
                problems.append(f"statements.yaml: a row has `system`, `statement` and may have `said_by`: {row}")
                continue
            told = f"statements.yaml: {row['system']}: {row['statement']}"
            if said:
                if (said["page"], said["passage"]) not in written:
                    problems.append(f"{told}: there is no passage {said['page']}#{said['passage']}")
            else:
                (problems if self.systems[row["system"]] else reports).append(f"{told}: no passage says it")
        return problems, reports

    def check(self) -> tuple[list[str], list[str]]:
        """What fails, and what is only reported."""
        problems = list(self.mark_problems) + uses.check(self.passages, self.uses)
        for block, key in (("confirmations", _pair), ("agreements", lambda row: row["page"])):
            seen = set()
            for row in self.rows[block]:
                if key(row) in seen:
                    problems.append(f"reviews.yaml: {block}: two rows for {key(row)}")
                seen.add(key(row))
        for block in ("confirmations", "decisions", "agreements"):
            problems += [
                f"reviews.yaml: {block}: the editor made the change: {row['editor']}"
                for row in self.rows[block]
                if row["editor"] == row["change_by"]
            ]
        problems += [
            f"reviews.yaml: confirmations: there is no passage and thing {_shown(_pair(row))}"
            for row in self.rows["confirmations"]
            if _pair(row) not in self.pairs
        ]
        problems += [f"{_shown(pair)}: {reason}" for pair, reason in self.waiting()]
        above = self.above()
        for name, (before, _) in sorted(self.moved().items()):
            listed = ", ".join(sorted({f"{page}#{passage}" for page, passage, _ in above[name]}))
            state = "changed" if before else "new"
            problems.append(f"{name}: {state} further down, to be decided; above it: {listed}")

        written = {path.relative_to(self.root).as_posix(): path for path in passages.page_files(self.root)}
        agreed = {row["page"]: row["page_is"] for row in self.rows["agreements"]}
        for page, path in written.items():
            if page not in agreed:
                problems.append(f"{page}: the editor has not agreed to the page")
            elif agreed[page] != fingerprint(path.read_text(encoding="utf-8")):
                problems.append(f"{page}: the page changed after the editor agreed to it")
        problems += [f"reviews.yaml: agreements: there is no page {page}" for page in agreed if page not in written]

        wrong, reports = self._statements()
        return problems + self._named() + wrong, reports

    # The commands that write.

    def _may_write(self, change_by: str, editor: str) -> None:
        if os.environ.get("GITHUB_ACTIONS"):
            raise RefusedError("no command that writes runs on GitHub")
        if change_by == editor:
            raise RefusedError("the editor cannot be the one who made the change")
        if self.mark_problems:  # a passage that cannot be read would lose its rows
            raise RefusedError("\n".join(self.mark_problems))

    def _save(self) -> None:
        """Write the rows, without those whose passage, thing or page is gone."""
        self.rows["confirmations"] = sorted(
            (row for row in self.rows["confirmations"] if _pair(row) in self.pairs), key=_pair
        )
        for decision in self.rows["decisions"]:
            decision["open"] = [pair for pair in decision["open"] if tuple(pair) in self.pairs]
        written = {path.relative_to(self.root).as_posix() for path in passages.page_files(self.root)}
        self.rows["agreements"] = sorted(
            (row for row in self.rows["agreements"] if row["page"] in written), key=lambda row: row["page"]
        )
        self.rows["below"] = dict(sorted(self.rows["below"].items()))
        path = self.root / REVIEWS
        staged = path.with_name(path.name + ".tmp")
        staged.write_text(HEADER + yaml.safe_dump(self.rows, sort_keys=False, width=100), encoding="utf-8")
        staged.replace(path)

    def confirm(self, pair: Pair, *, change_by: str, by: str, editor: str, looked_at: str, led_to: str) -> None:
        self._may_write(change_by, editor)
        if pair not in self.pairs or pair[2] not in self.things:
            raise RefusedError(f"there is no passage and thing {_shown(pair)}")
        thing = self.things[pair[2]]
        row = {
            "passage": {"page": pair[0], "name": pair[1]},
            "thing": pair[2],
            "passage_is": fingerprint(self.pairs[pair].text),
            "thing_is": copy.deepcopy(thing.parts),  # rows that share it would be written as YAML aliases
            "change_by": change_by,
            "by": by,
            "looked_at": looked_at,
            "editor": editor,
            "led_to": led_to,
        }
        self.rows["confirmations"] = [old for old in self.rows["confirmations"] if _pair(old) != pair] + [row]
        # A line that is there is renewed by `decide` only.
        for name, digest in thing.below.items():
            self.rows["below"].setdefault(name, digest)
        for decision in self.rows["decisions"]:
            if list(pair) in decision["open"]:
                decision["open"].remove(list(pair))
                decision["became_wrong"] += led_to == "corrected"
        self._save()

    def decide(
        self, functions: list[str], *, behaviour: str, evidence: str, change_by: str, by: str, editor: str
    ) -> None:
        self._may_write(change_by, editor)
        if behaviour == "same" and not evidence.strip():
            raise RefusedError("`same` needs its evidence")
        moved, above = self.moved(), self.above()
        if unknown := [name for name in functions if name not in moved]:
            raise RefusedError("no change further down to decide for: " + ", ".join(unknown))
        pairs = sorted({pair for name in functions for pair in above[name]})
        self.rows["decisions"].append(
            {
                "functions": [
                    {"function": name, "before": moved[name][0], "after": moved[name][1]} for name in functions
                ],
                "behaviour": behaviour,
                "evidence": evidence,
                "passages_above": len({pair[:2] for pair in pairs}),
                "open": [list(pair) for pair in pairs] if behaviour == "different" else [],
                "became_wrong": 0,
                "change_by": change_by,
                "by": by,
                "editor": editor,
                "date": datetime.date.today().isoformat(),
            }
        )
        self.rows["below"].update({name: moved[name][1] for name in functions})
        self._save()

    def agree(self, page: str, *, change_by: str, editor: str) -> None:
        self._may_write(change_by, editor)
        written = {path.relative_to(self.root).as_posix(): path for path in passages.page_files(self.root)}
        if page not in written:
            raise RefusedError(f"there is no written page {page}")
        row = {
            "page": page,
            "page_is": fingerprint(written[page].read_text(encoding="utf-8")),
            "change_by": change_by,
            "editor": editor,
            "date": datetime.date.today().isoformat(),
        }
        self.rows["agreements"] = [old for old in self.rows["agreements"] if old["page"] != page] + [row]
        self._save()

    # Looking.

    def show(self, wanted: str = "") -> str:
        page, _, name = wanted.partition("#")
        lines = []
        for pair, reason in self.waiting():
            if (page and pair[0] != page) or (name and pair[1] != name):
                continue
            lines += [f"== {_shown(pair)}", reason, "", self.pairs[pair].text, ""]
            if entry := self.things[pair[2]].entry:
                lines += [f"-- {pair[2]}", entry.text]
                facts = [("allowed", entry.allowed), ("default", entry.default), ("value version", entry.value_version)]
                lines += [f"{label}: {value}" for label, value in facts if value is not None]
                lines += ["behind it: " + ", ".join(root.name for root in entry.roots), ""]
        above = self.above()
        unconfirmed = {pair for pair, _ in self.waiting()}
        for function, (before, _) in sorted(self.moved().items()):
            pairs = above[function]
            if page and not any(pair[0] == page for pair in pairs):
                continue
            # A new function under pairs that all wait gets its line when they are confirmed.
            if before or any(pair not in unconfirmed for pair in pairs):
                lines.append(f"{function}: {'changed' if before else 'new'} further down, {len(pairs)} pairs above")
        return "\n".join(lines) or "nothing waits"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    return "" if done.returncode else done.stdout


def report(root: Path, last: int) -> str:
    """What the last `last` commits that changed the rows, and the checkout, asked for."""
    name = REVIEWS.as_posix()
    commits = _git(root, "log", f"-n{last}", "--format=%H", "--", name).split()
    path = root / REVIEWS
    versions = [(path.read_text(encoding="utf-8") if path.is_file() else "", _git(root, "show", f"HEAD:{name}"))]
    versions += [(_git(root, "show", f"{one}:{name}"), _git(root, "show", f"{one}~1:{name}")) for one in commits]

    def key(decision: dict) -> str:
        return json.dumps([decision["functions"], decision["change_by"], decision["date"]])

    asked: list[dict] = []
    decisions: dict[str, dict] = {}
    for new, old in versions:  # the newest first, so the first sight of a decision is its last state
        new, old = _load(new), _load(old)
        asked += [row for row in new["confirmations"] if row not in old["confirmations"]]
        before = {key(decision) for decision in old["decisions"]}
        for decision in new["decisions"]:
            if key(decision) not in before:
                decisions.setdefault(key(decision), decision)
    current = {key(decision): decision for decision in _load(versions[0][0])["decisions"]}
    decisions = {one: current.get(one, decision) for one, decision in decisions.items()}
    above = [decision["passages_above"] for decision in decisions.values()]
    return "\n".join(
        [
            f"confirmations asked for: {len(asked)}",
            f"led to a corrected passage: {sum(row['led_to'] == 'corrected' for row in asked)}",
            f"changes further down: {len(above)}; passages above each: {', '.join(map(str, above)) or 'none'}",
            f"passages that had become wrong: {sum(decision['became_wrong'] for decision in decisions.values())}",
        ]
    )


def main(argv: list[str] | None = None, review: Review | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show").add_argument("wanted", nargs="?", default="", metavar="PAGE[#PASSAGE]")
    confirm = commands.add_parser("confirm")
    confirm.add_argument("passage", metavar="PAGE#PASSAGE")
    confirm.add_argument("thing")
    confirm.add_argument("--looked-at", required=True)
    confirm.add_argument("--led-to", required=True, choices=("corrected", "unchanged"))
    decide = commands.add_parser("decide")
    decide.add_argument("functions", nargs="+", metavar="FUNCTION")
    decide.add_argument("--behaviour", required=True, choices=("same", "different"))
    decide.add_argument("--evidence", default="")
    agree = commands.add_parser("agree")
    agree.add_argument("page")
    for one in (confirm, decide, agree):
        one.add_argument("--change-by", required=True)
        one.add_argument("--editor", required=True)
    for one in (confirm, decide):
        one.add_argument("--by", required=True)
    commands.add_parser("check")
    commands.add_parser("report").add_argument("--last", type=int, default=20)
    args = vars(parser.parse_args(argv))
    command = args.pop("command")

    if command == "report":
        print(report(review.root if review else reference.ROOT, args["last"]))
        return 0
    review = review or Review()
    try:
        if command == "check":
            problems, reports = review.check()
            print("\n".join([*(f"reported: {line}" for line in reports), *problems]))
            print(f"compared {len(review.pairs)} pairs of passage and thing. {LIMITS}")
            return 1 if problems else 0
        if command == "show":
            print(review.show(args["wanted"]))
        elif command == "confirm":
            page, _, name = args.pop("passage").partition("#")
            review.confirm((page, name, args.pop("thing")), **args)
        elif command == "decide":
            review.decide(args.pop("functions"), **args)
        else:
            review.agree(args.pop("page"), **args)
    except RefusedError as reason:
        print(reason)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
