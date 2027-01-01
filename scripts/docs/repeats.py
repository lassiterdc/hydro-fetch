#!/usr/bin/env python3
"""Refuse a sentence that stands twice.

The sentences of the written pages, the README, the file for contributors and the description of the
package are compared with each other and with the texts of the code. Code blocks, headings and table
heads are not sentences. Two entries of the code may share a sentence, because each is read alone.

    uv run --locked --group docs --python 3.13 python scripts/docs/repeats.py

It reads the finished site of the last build. Status 0 means no sentence stands twice; 1 that one
does or that the texts cannot be read.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable

import griffe
import kinds
import reference
import yaml
from markdown_it import MarkdownIt
from passages import without_marks

# The end of a sentence; `e.g.` and `i.e.` end none.
_END = re.compile(r"(?<=[.!?])(?<!e\.g\.)(?<!i\.e\.)\s+")


def sentences(markdown: str) -> list[str]:
    """The sentences of a Markdown text, without their last mark."""
    tokens = MarkdownIt("commonmark").enable("table").parse(without_marks(markdown))
    found, table_head, heading = [], False, False
    for token in tokens:
        if token.type in ("thead_open", "thead_close"):
            table_head = token.type == "thead_open"
        elif token.type in ("heading_open", "heading_close"):
            heading = token.type == "heading_open"
        elif token.type == "inline" and not table_head and not heading:
            words = "".join(
                " " if child.type in ("softbreak", "hardbreak") else child.content
                for child in token.children or []
                if child.type in ("text", "code_inline", "softbreak", "hardbreak")
            )
            for part in _END.split(" ".join(words.split())):
                sentence = part.rstrip(".!?:")
                # A short piece without a mark, such as a title in a list or a cell, is no sentence.
                if len(sentence.split()) >= (2 if part.endswith((".", "!", "?")) else 4):
                    found.append(sentence)
    return found


def _code_texts(words: str) -> Iterable[str]:
    """The texts of an entry of the code, which may have the sections of a docstring."""
    for section in griffe.Docstring(words).parse("google", warnings=False):
        value = section.value
        if isinstance(value, str):
            yield value
        elif isinstance(value, list):
            yield from (item.description for item in value if getattr(item, "description", None))
        else:
            yield getattr(value, "description", "")


def _sentences_of(text: kinds.Text, is_entry: bool) -> list[str]:
    if is_entry:
        return [sentence for part in _code_texts(text.read()) for sentence in sentences(part)]
    if text.name.endswith(".cff"):
        data = yaml.safe_load(text.read())
        return [sentence for value in data.values() if isinstance(value, str) for sentence in sentences(value)]
    return sentences(text.read())


def repeated(texts: Iterable[kinds.Text], entries: Iterable[str]) -> list[str]:
    """One line for each sentence that stands twice, unless only entries of the code hold it."""
    entries = set(entries)
    places: dict[str, list[str]] = {}
    written: set[str] = set()
    for text in texts:
        is_entry = text.name in entries
        for sentence in _sentences_of(text, is_entry):
            places.setdefault(sentence, []).append(text.name)
            if not is_entry:
                written.add(sentence)
    return [
        f"{', '.join(found)}: the sentence stands twice: {sentence}"
        for sentence, found in places.items()
        if len(found) > 1 and sentence in written
    ]


def main() -> int:
    try:
        entries = dict(reference.entries())
        # `present` and `griffe` hand out the texts of the code that no check of repeats lists.
        texts = {
            text.name: text
            for check in ("repeats", "present", "griffe")
            for text in kinds.texts(check, entries=entries)
        }
        problems = repeated(texts.values(), entries)
    except (kinds.KindsError, reference.RefusedError) as reason:
        print(f"the sentences cannot be compared:\n{reason}", file=sys.stderr)
        return 1
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"no sentence stands twice in {len(texts)} texts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
