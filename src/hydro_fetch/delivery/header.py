"""Comment headers that state every fact exactly, in short words and lines.

A fact is one line ``;; name: value`` with the value as ASCII JSON text. A line that goes on
starts with ``;;`` and three spaces. The text is broken only at its spaces: a word longer than
40 characters is cut, each piece that goes on ends in one backslash, a backslash of the text is
written twice, and a space beside another space or at an end of the text is written as its JSON
code ``\\u0020``. No word is longer than 40 characters and no line longer than 100.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

__all__ = ["LINE", "WORD", "lines", "parse"]

WORD = 40
LINE = 100
_CONTINUATION = ";;  "

# A space beside another space, or at an end of the text, becomes its JSON code \u0020.
_SPACE_AT_EDGE_OR_BESIDE = re.compile(r" (?= )|^ | $")
_SPACE_AFTER_SPACE = re.compile(r"(?<= ) ")


def _escape_spaces(_match: re.Match[str]) -> str:
    return "\\u0020"


def _escaped_text(value: Any) -> str:
    """Return `value` as ASCII JSON text with spaces that a line break could lose escaped."""
    text = json.dumps(value, sort_keys=True)
    text = _SPACE_AT_EDGE_OR_BESIDE.sub(_escape_spaces, text)
    return _SPACE_AFTER_SPACE.sub(_escape_spaces, text)


def _cut(word: str) -> list[str]:
    """Cut `word` into pieces of at most WORD characters, each going on with one backslash.

    A backslash of the text is written twice and the two are never separated.
    """
    units = ["\\\\" if character == "\\" else character for character in word]
    pieces: list[str] = []
    start = 0
    while start < len(units):
        if sum(len(unit) for unit in units[start:]) <= WORD:
            pieces.append("".join(units[start:]))
            break
        size = 0
        stop = start
        while stop < len(units) and size + len(units[stop]) <= WORD - 1:
            size += len(units[stop])
            stop += 1
        pieces.append("".join(units[start:stop]) + "\\")
        start = stop
    return pieces


def lines(facts: Mapping[str, Any]) -> list[str]:
    """Return the comment lines that state `facts` exactly, each at most LINE characters."""
    out: list[str] = []
    for name, value in facts.items():
        text = _escaped_text(value)
        pieces = [piece for word in text.split(" ") for piece in _cut(word)]
        line = f";; {name}:"
        for piece in pieces:
            if len(line) + 1 + len(piece) > LINE:
                out.append(line)
                line = _CONTINUATION
            line += " " + piece
        out.append(line)
    return out


def _tokens_to_text(tokens: list[str]) -> str:
    """Rebuild the escaped text from its space-separated pieces and undo the backslash doubling."""
    words: list[str] = []
    current = ""
    for token in tokens:
        trailing = len(token) - len(token.rstrip("\\"))
        if trailing % 2 == 1:
            current += token[:-1]
        else:
            current += token
            words.append(current)
            current = ""
    if current:
        words.append(current)
    return " ".join(words).replace("\\\\", "\\")


def parse(lines: Iterable[str] | str) -> dict[str, Any]:
    """Return the facts stated by `lines`, stopping at the first line that is not a comment.

    `lines` may be a sequence of lines or the whole text of a file.
    """
    stream = lines.splitlines() if isinstance(lines, str) else lines
    pieces: dict[str, list[str]] = {}
    current: str | None = None
    for raw in stream:
        line = raw.rstrip("\r\n")
        if not line.startswith(";;"):
            break
        if line.startswith(";;   "):
            if current is None:
                raise ValueError(f"continuation line before any fact: {line!r}")
            pieces[current].extend(line[5:].split(" "))
            continue
        body = line[3:]
        if ": " in body:
            name, _, rest = body.partition(": ")
        elif body.endswith(":"):
            name, rest = body[:-1], ""
        else:
            raise ValueError(f"header line is not 'name: value': {line!r}")
        current = name
        pieces[name] = rest.split(" ") if rest else []
    return {name: json.loads(_tokens_to_text(tokens)) for name, tokens in pieces.items()}
