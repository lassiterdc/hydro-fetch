"""Read the code blocks of a written page, give each its fate and refuse what would go around the run.

Every `python` block is a step, which is run. A `bash` block is a step unless it is a checkout
command, which calls `git`, `gh`, `uv` or a file or module that the wheel does not hold, or it has
the mark `<!-- by-hand: NAME, needs: NEED -->`. A checkout command is not run: `bash -n` has to
accept it, each file it names has to be tracked, and the help of a script has to know each option.
No mark exempts a step. `run_pages.py` runs what this module finds.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt

# What a step run by hand can need.
NEEDS = ("cluster",)
RUN_LANGUAGES = ("python", "bash")
# Forms that show commands in another way, which no run would reach.
REFUSED_LANGUAGES = ("sh", "shell", "console", "html", "latex")
OTHER_LANGUAGES = ("", "text", "yaml", "json", "toml", "markdown", "ini", "csv")
COMMANDS = {
    "$",
    "apptainer",
    "bash",
    "cd",
    "conda",
    "curl",
    "docker",
    "gh",
    "git",
    "hydro-fetch",
    "mamba",
    "pip",
    "pip3",
    "python",
    "python3",
    "sbatch",
    "sh",
    "sha256sum",
    "snakemake",
    "srun",
    "uv",
    "uvx",
    "wget",
}
CHECKOUT_PROGRAMS = ("git", "gh", "uv", "uvx")
# Words that do not decide whether a block holds steps or checkout commands.
_NEUTRAL = ("cd", "echo", "export", "set", "true", "for", "done", "fi", "[", "[[")
_PREFIXES = ("env", "time", "nohup", "exec", "command", "if", "then", "else", "while", "do", "!")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_PYTHON = re.compile(r"python(3(\.\d+)?)?")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)(\w+)\1")
_BY_HAND = re.compile(r"<!--\s*by-hand:\s*([\w-]+),\s*needs:\s*([\w-]+)\s*-->")
_HIDDEN = re.compile(r"<!--\s*output:\s*hidden\s*-->")
_STEP_MARK = re.compile(r"<!--\s*(by-hand|output)\b")
_COMMENT_LINE = re.compile(r"<!--(?:(?!-->).)*-->")
# A value in a sentence; a span of inline code is matched first, so a mark shown as code stays.
VALUE_OR_SPAN = re.compile(r"(?P<code>(?<!`)(`+)(?!`).+?(?<!`)\2(?!`))|<!--\s*value:\s*(?P<name>.*?)\s*-->")


@dataclass(frozen=True)
class Block:
    """One code block of a page."""

    page: str
    # Lines of the source, counted from 0: the opening line and the line after the block.
    first: int
    end: int
    language: str
    code: str
    # `step`, `checkout`, `by-hand` or `other`.
    fate: str
    # The name of a step by hand.
    name: str | None = None
    hidden: bool = False
    # The number of headings above the block; one passage has one number.
    passage: int = 0

    @property
    def where(self) -> str:
        return f"{self.page}:{self.first + 1}"


@dataclass(frozen=True)
class Value:
    """A mark `<!-- value: NAME -->`."""

    line: int
    name: str
    passage: int


@dataclass(frozen=True)
class Page:
    """The blocks and value marks of one page, and what is refused."""

    blocks: list[Block]
    values: list[Value]
    # The lines of code blocks, and the first line of each heading.
    code_lines: set[int]
    headings: list[tuple[int, int]]
    problems: list[str]


@dataclass(frozen=True)
class _Call:
    """What one command of a `bash` block runs."""

    kind: str  # `step`, `checkout` or `neutral`
    file: str | None = None
    module: str | None = None
    arguments: tuple[str, ...] = ()


def _commands(code: str) -> Iterator[list[str]]:
    """The simple commands of a `bash` text, each as its words."""
    end = None
    for line in code.replace("\\\n", " ").split("\n"):
        if end is not None:
            end = None if line.strip() == end else end
            continue
        if found := _HEREDOC.search(line):
            end = found[2]
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            words = list(lexer)
        except ValueError:  # a quote that goes on in the next line
            words = line.split()
        command: list[str] = []
        for word in words:
            if word and set(word) <= set(";&|()"):
                if command:
                    yield command
                command = []
            else:
                command.append(word)
        if command:
            yield command


def _module_file(root: Path, module: str) -> str | None:
    """The file of a module that the checkout holds and the wheel does not."""
    path = module.replace(".", "/")
    if module == "hydro_fetch" or module.startswith("hydro_fetch."):
        if not (module == "hydro_fetch.equivalence" or module.startswith("hydro_fetch.equivalence.")):
            return None
        path = f"src/{path}"
    for name in (f"{path}.py", f"{path}/__main__.py"):
        if (root / name).is_file():
            return name
    # An absent module of the equivalence package is still one the wheel does not hold.
    return f"{path}.py" if path.startswith("src/") else None


def _call(words: list[str], root: Path, start: Collection[str]) -> _Call:
    while words and (_ASSIGNMENT.match(words[0]) or words[0] in _PREFIXES):
        words = words[1:]
    if not words or words[0] in _NEUTRAL:
        return _Call("neutral")
    program, rest = words[0], words[1:]
    if program == "uv" and rest[:1] == ["run"]:
        # The script that `uv run` starts has to be there and to know its options.
        for number, word in enumerate(rest):
            if _PYTHON.fullmatch(word) or word.endswith(".py"):
                inner = _call(rest[number:], root, ())
                return _Call("checkout", inner.file, inner.module, inner.arguments)
    if program in CHECKOUT_PROGRAMS:
        return _Call("checkout")
    if _PYTHON.fullmatch(program) or program in ("bash", "sh"):
        for number, word in enumerate(rest):
            if word == "-c":
                return _Call("step")
            if word == "-m" and number + 1 < len(rest):
                module = rest[number + 1]
                file = _module_file(root, module)
                if file is None:
                    return _Call("step")
                return _Call("checkout", file, module, tuple(rest[number + 2 :]))
            if not word.startswith("-"):
                program, rest = word, rest[number + 1 :]
                break
        else:
            return _Call("step")
    elif "/" not in program and not program.endswith(".py"):
        return _Call("step")
    # A file of the machine, or one the page starts with, is not a file of the checkout.
    if program.startswith(("/", "~", "$", "<")) or program.removeprefix("./") in start:
        return _Call("step")
    return _Call("checkout", program.removeprefix("./"), None, tuple(rest))


def _help_problem(root: Path, call: _Call) -> str | None:
    """An option that the script or module does not know."""
    # What follows `--` belongs to a command that the script starts.
    arguments = call.arguments[: call.arguments.index("--")] if "--" in call.arguments else call.arguments
    words = [word.strip("[]") for word in arguments]
    options = [word.partition("=")[0] for word in words if word.startswith("-") and word.strip("-")]
    if not options:
        return None
    script = root / call.file
    with script.open("rb") as file:
        python = script.suffix == ".py" or b"python" in file.readline()
    if not python:
        # Another program is not started, because it may not know `--help` and act at once.
        known = script.read_text(encoding="utf-8")
    else:
        leading = []
        for word in arguments:
            if word.startswith(("-", "[")):
                break
            leading.append(word)
        program = ["-m", call.module] if call.module else [call.file]
        done = subprocess.run(
            [sys.executable, *program, *leading, "--help"],
            cwd=root,
            capture_output=True,
            text=True,
            env=os.environ | {"PYTHONPATH": str(root / "src")},
            timeout=120,
        )
        if done.returncode:
            return f"`{call.file} --help` ended with status {done.returncode}: {done.stderr.strip()[-400:]}"
        known = done.stdout
    unknown = [option for option in options if not re.search(rf"(?<![\w-]){re.escape(option)}(?![\w-])", known)]
    return f"`{call.file}` does not know the option {', '.join(unknown)}" if unknown else None


def _checkout_problems(root: Path, code: str, calls: list[tuple[list[str], _Call]], tracked: set[str]) -> list[str]:
    problems = []
    done = subprocess.run(["bash", "-n"], input=code, capture_output=True, text=True)
    if done.returncode:
        problems.append(f"bash cannot read the command: {done.stderr.strip()}")
    folders = {name.rsplit("/", depth)[0] for name in tracked for depth in range(1, name.count("/") + 1)}
    tops = {folder.partition("/")[0] for folder in folders}
    for words, call in calls:
        named = [call.file] if call.file else []
        for word in words[1:]:
            path = word.rpartition("=")[2].strip("[]").removeprefix("./").rstrip("/")
            if "/" in path and path.partition("/")[0] in tops and not any(sign in path for sign in "$*{<:"):
                named.append(path)
        absent = [name for name in dict.fromkeys(named) if name not in tracked | folders]
        problems += [f"the file `{name}` is not tracked" for name in absent]
        if call.file and call.file in tracked and (problem := _help_problem(root, call)):
            problems.append(problem)
    return problems


def _marks_above(lines: list[str], first: int, used: set[int]) -> list[str]:
    """The comments that stand on lines of their own before a block."""
    marks, number = [], first - 1
    while number >= 0:
        line = lines[number].strip()
        if line and not _COMMENT_LINE.fullmatch(line):
            break
        if line:
            marks.append(line)
            used.add(number)
        number -= 1
    return marks


def _fate(
    block: dict, marks: list[str], root: Path, tracked: set[str], start: Collection[str]
) -> tuple[str, str | None, list[str]]:
    language, code = block["language"], block["code"]
    problems = []
    by_hand = next((mark for mark in marks if re.match(r"<!--\s*by-hand\b", mark)), None)
    if language in REFUSED_LANGUAGES:
        return "other", None, [f"the language `{language}` is refused; write `bash` or `python`"]
    if language not in RUN_LANGUAGES:
        words = code.split(maxsplit=1)
        if words and words[0] in COMMANDS:
            problems.append(f"a command stands in a block of the language `{language or 'none'}`; write `bash`")
        elif language not in OTHER_LANGUAGES:
            problems.append(f"the language `{language}` is unknown")
        if by_hand:
            problems.append("the mark `by-hand` stands only before a `bash` block")
        return "other", None, problems
    if any(line.lstrip().startswith(("!", "%")) for line in code.split("\n")):
        problems.append("a line that begins with `!` or `%` is refused")
    if by_hand:
        found = _BY_HAND.fullmatch(by_hand)
        if language != "bash":
            problems.append("the mark `by-hand` stands only before a `bash` block")
        elif not found:
            problems.append("the mark is `<!-- by-hand: NAME, needs: NEED -->`")
        elif found[2] not in NEEDS:
            problems.append(f"a step by hand cannot need `{found[2]}`; it can need {', '.join(NEEDS)}")
        else:
            return "by-hand", found[1], problems
        return "step", None, problems
    if language == "python":
        return "step", None, problems
    calls = [(words, _call(words, root, start)) for words in _commands(code)]
    kinds = {call.kind for _, call in calls} - {"neutral"}
    if kinds == {"checkout"}:
        return "checkout", None, problems + _checkout_problems(root, code, calls, tracked)
    if "checkout" in kinds:
        problems.append("the block holds steps and checkout commands; put them into blocks of their own")
    return "step", None, problems


def _tokens(text: str) -> list:
    return MarkdownIt("commonmark").enable("table").parse(text)


def code_lines(text: str) -> set[int]:
    """The lines of the code blocks of a text, counted from 0."""
    return {line for token in _tokens(text) if token.type in ("fence", "code_block") for line in range(*token.map)}


def item_lines(text: str) -> set[int]:
    """The first line of each item of a list, counted from 0."""
    return {token.map[0] for token in _tokens(text) if token.type == "list_item_open"}


def read(page: str, text: str, root: Path, tracked: set[str], start: Collection[str] = ()) -> Page:
    """The blocks of the page `page` with their fates; `start` are the files the page starts with."""
    lines = text.split("\n")
    tokens = _tokens(text)
    headings = [(token.map[0], token.map[1]) for token in tokens if token.type == "heading_open"]

    def passage(line: int) -> int:
        return sum(first <= line for first, _ in headings)

    blocks, problems, in_code, used = [], [], set(), set()
    for token in tokens:
        if token.type not in ("fence", "code_block"):
            continue
        first, end = token.map
        in_code.update(range(first, end))
        words = token.info.split()
        language = words[0].lower() if words else ""
        marks = _marks_above(lines, first, used)
        fate, name, wrong = _fate({"language": language, "code": token.content}, marks, root, tracked, start)
        hidden = any(_HIDDEN.fullmatch(mark) for mark in marks)
        block = Block(page, first, end, language, token.content, fate, name, hidden, passage(first))
        blocks.append(block)
        problems += [f"{block.where}: {problem}" for problem in wrong]
    for number, line in enumerate(lines):
        if number not in in_code and number not in used and _STEP_MARK.match(line.strip()):
            problems.append(f"{page}:{number + 1}: the mark stands before no block")
    with_steps = {block.passage for block in blocks if block.fate in ("step", "by-hand")}
    problems += [
        f"{block.where}: a typed result; the run puts in what a step prints"
        for block in blocks
        if block.language == "text" and block.passage in with_steps
    ]
    run_here = {block.passage for block in blocks if block.fate == "step" and block.language == "python"}
    values = []
    for number, line in enumerate(lines):
        if number in in_code:
            continue
        for found in VALUE_OR_SPAN.finditer(line):
            if found["code"]:
                continue
            value = Value(number, found["name"], passage(number))
            values.append(value)
            if not value.name.isidentifier():
                problems.append(f"{page}:{number + 1}: `{value.name}` is no name of Python")
            elif value.passage not in run_here:
                problems.append(f"{page}:{number + 1}: the passage of the value has no `python` step")
    return Page(blocks, values, in_code, headings, problems)
